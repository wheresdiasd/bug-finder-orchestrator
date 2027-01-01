"""Mocked test suite for Unit 1A: shared state, routing, logging, and Stage 1."""

import base64
import json
from pathlib import Path
from typing import Any

import pytest
from langchain_core.messages import HumanMessage, SystemMessage
from langchain_openai import ChatOpenAI

from src.orchestrator.cli import main as cli_main
from src.orchestrator.event_logger import EventLogger
from src.orchestrator import models
from src.orchestrator.models import get_model, get_model_by_spec, resolve_model_name
from src.orchestrator.prompt_registry import load_manifest
from src.orchestrator.schemas import ReportSummary, BugReportInput, EventType, RunStatus, StageName
from src.orchestrator.stage1_intent import run_stage1
from src.orchestrator.state import create_initial_state


class _FakeStructuredModel:
    """Test double recording structured invocations and returning a fixed summary."""

    def __init__(self, summary: ReportSummary, capture: dict[str, Any]) -> None:
        self._summary = summary
        self._capture = capture

    def invoke(self, messages: list[Any]) -> ReportSummary:
        self._capture["messages"] = messages
        return self._summary


class _FakeChatModel:
    """Test double mimicking ChatOpenAI.with_structured_output."""

    def __init__(self, model: str, summary: ReportSummary, capture: dict[str, Any]) -> None:
        self.model_name = model
        self._summary = summary
        self._capture = capture

    def with_structured_output(self, schema: type[ReportSummary]) -> _FakeStructuredModel:
        self._capture["schema"] = schema
        return _FakeStructuredModel(self._summary, self._capture)


def test_vague_report_routes_to_details_missing(tmp_path: Path) -> None:
    """Vague bug report enters details_missing with a hypothesis and proceeds."""
    capture: dict[str, Any] = {}
    expected_summary = ReportSummary(
        page="unknown",
        expected_behavior="Application works properly",
        actual_behavior="Something is broken",
        possible_failure="Checkout page UI or promo submission API returning an error",
        missing_info=["Which page or route is affected?", "What steps reproduce it?"],
    )
    model = _FakeChatModel("gpt-4o-mini", expected_summary, capture)
    logger = EventLogger(tmp_path / "events.jsonl")
    state = create_initial_state(BugReportInput(text="it's broken"), run_id="run-vague")

    result = run_stage1(state, model=model, logger=logger)

    assert result.status == RunStatus.DETAILS_MISSING
    assert result.proceed_to_stage2 is True
    assert result.summary.possible_failure
    assert len(result.summary.missing_info) == 2
    assert state["status"] == RunStatus.DETAILS_MISSING
    assert state["summary"] == expected_summary
    assert capture["schema"] is ReportSummary
    assert isinstance(capture["messages"][0], SystemMessage)
    assert isinstance(capture["messages"][1], HumanMessage)
    assert capture["messages"][1].content == "it's broken"


def test_complete_report_with_image_routes_to_vision_and_logs_jsonl(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Complete report with image routes to vision tier, encodes base64, and logs."""
    monkeypatch.delenv("VISION_MODEL", raising=False)
    monkeypatch.delenv("TRIAGE_MODEL", raising=False)
    monkeypatch.setenv("OPENAI_VISION_MODEL", "gpt-4o-vision-test")
    monkeypatch.setenv("OPENAI_TRIAGE_MODEL", "gpt-4o-mini-test")
    log_path = tmp_path / "pipeline.jsonl"
    logger = EventLogger(log_path)

    # First run: vague report without image
    vague_capture: dict[str, Any] = {}
    vague_summary = ReportSummary(
        page="unknown",
        expected_behavior="Page loads",
        actual_behavior="Blank screen",
        possible_failure="Client bundle crash or uncaught JS error on route load",
        missing_info=["Provide URL and reproduction steps."],
    )
    vague_state = create_initial_state(BugReportInput(text="broken"), run_id="run-1")
    vague_result = run_stage1(
        vague_state,
        model=_FakeChatModel("gpt-4o-mini-test", vague_summary, vague_capture),
        logger=logger,
    )
    assert vague_result.status == RunStatus.DETAILS_MISSING
    assert vague_result.proceed_to_stage2 is True

    # Second run: complete report with screenshot routed via get_model()
    image_bytes = b"\x89PNG\r\n\x1a\nfake-png-payload"
    image_file = tmp_path / "bug.png"
    image_file.write_bytes(image_bytes)

    vision_capture: dict[str, Any] = {}
    complete_summary = ReportSummary(
        page="/checkout",
        expected_behavior="Clicking Pay submits the order",
        actual_behavior="Button stays disabled after valid card entry",
        possible_failure="Form validation state fails to enable the Pay button",
        missing_info=[],
    )

    def _fake_init_chat_model(model: str, **kwargs: Any) -> _FakeChatModel:
        vision_capture["selected_model"] = model
        vision_capture["model_kwargs"] = kwargs
        return _FakeChatModel(model, complete_summary, vision_capture)

    monkeypatch.setattr("src.orchestrator.models.init_chat_model", _fake_init_chat_model)

    complete_state = create_initial_state(
        BugReportInput(
            text="On /checkout, entering a valid card leaves Pay disabled.",
            image_path=str(image_file),
        ),
        run_id="run-2",
    )
    complete_result = run_stage1(complete_state, logger=logger)

    assert complete_result.status == RunStatus.COMPLETE
    assert complete_result.summary == complete_summary
    assert complete_state["status"] == RunStatus.COMPLETE
    assert vision_capture["selected_model"] == "openai:gpt-4o-vision-test"
    assert vision_capture["model_kwargs"] == {"timeout": 60, "max_retries": 2}

    human_content = vision_capture["messages"][1].content
    assert isinstance(human_content, list)
    assert human_content[0] == {
        "type": "text",
        "text": "On /checkout, entering a valid card leaves Pay disabled.",
    }
    expected_b64 = base64.b64encode(image_bytes).decode("ascii")
    assert human_content[1] == {
        "type": "image_url",
        "image_url": {"url": f"data:image/png;base64,{expected_b64}"},
    }

    lines = log_path.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 4
    records = [json.loads(line) for line in lines]
    for record in records:
        assert {"ts", "run_id", "stage", "event", "payload"} == set(record.keys())
        assert record["stage"] == StageName.EXTRACT_INTENT.value

    assert [r["run_id"] for r in records] == ["run-1", "run-1", "run-2", "run-2"]
    assert [r["event"] for r in records] == [
        EventType.STAGE_STARTED.value,
        EventType.STAGE_COMPLETED.value,
        EventType.STAGE_STARTED.value,
        EventType.STAGE_COMPLETED.value,
    ]
    assert records[0]["payload"]["has_image"] is False
    assert records[0]["payload"]["prompt_id"] == "extract_bug_intent"
    assert records[0]["payload"]["prompt_version"] == load_manifest()["extract_bug_intent"]
    assert len(records[0]["payload"]["prompt_hash"]) == 8
    assert records[1]["payload"]["status"] == "details_missing"
    assert records[2]["payload"]["has_image"] is True
    assert records[2]["payload"]["prompt_id"] == "extract_bug_intent"
    assert records[3]["payload"]["status"] == "complete"


def test_get_model_tiers_defaults_and_env_overrides(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """get_model routes vision, triage, and coding tiers with defaults and env vars."""
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test-key")
    for var in (
        "VISION_MODEL", "TRIAGE_MODEL", "CODING_MODEL",
        "OPENAI_VISION_MODEL", "OPENAI_TRIAGE_MODEL", "OPENAI_CODING_MODEL", "INVESTIGATE_MODEL",
    ):
        monkeypatch.delenv(var, raising=False)

    vision_default = get_model(StageName.EXTRACT_INTENT, has_image=True)
    triage_default = get_model(StageName.EXTRACT_INTENT, has_image=False)
    repro_default = get_model("classify", has_image=False)
    # No stage uses the coding tier today, so the test puts one on it.
    monkeypatch.setattr(models, "_stage_tier", lambda stage: "coding" if stage == StageName.INVESTIGATE else "triage")
    coding_default = get_model(StageName.INVESTIGATE, has_image=False)
    coding_by_text = get_model("investigate", has_image=False)

    assert isinstance(vision_default, ChatOpenAI)
    assert vision_default.model_name == "gpt-6-luna"
    assert vision_default.request_timeout == 60.0
    assert vision_default.max_retries == 2
    assert triage_default.model_name == "gpt-6-luna"
    assert repro_default.model_name == "gpt-6-luna"
    assert coding_default.model_name == "gpt-6.1-terra"
    assert coding_default.request_timeout == 120.0
    assert coding_by_text.model_name == "gpt-6.1-terra"

    monkeypatch.setenv("OPENAI_VISION_MODEL", "gpt-6.1-terra")
    monkeypatch.setenv("OPENAI_TRIAGE_MODEL", "gpt-6-luna")
    monkeypatch.setenv("CODING_MODEL", "openai:gpt-6.2-sol")

    assert get_model(StageName.EXTRACT_INTENT, has_image=True).model_name == "gpt-6.1-terra"
    assert get_model(StageName.CLASSIFY).model_name == "gpt-6-luna"
    assert get_model("investigate").model_name == "gpt-6.2-sol"
    assert get_model(StageName.INVESTIGATE).model_name == "gpt-6.2-sol"

    monkeypatch.setenv("CODING_MODEL", "anthropic:claude-sonnet-5-5")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test-key")
    assert resolve_model_name(StageName.INVESTIGATE) == "anthropic:claude-sonnet-5-5"
    anthropic_model = get_model(StageName.INVESTIGATE)
    assert anthropic_model.model == "claude-sonnet-5-5"

    monkeypatch.setenv("TRIAGE_MODEL", "google_genai:gemini-3.8-flash")
    monkeypatch.setenv("GOOGLE_API_KEY", "test-google-key")
    gemini_model = get_model(StageName.EXTRACT_INTENT)
    assert "gemini-3.8-flash" in gemini_model.model

    monkeypatch.setenv("VISION_MODEL", "gemini:gemini-3.8-pro")
    assert resolve_model_name(StageName.EXTRACT_INTENT, has_image=True) == "google_genai:gemini-3.8-pro"
    gemini_alias_model = get_model(StageName.EXTRACT_INTENT, has_image=True)
    assert "gemini-3.8-pro" in gemini_alias_model.model

    monkeypatch.setenv("TRIAGE_MODEL", "ollama:qwen2.5:7b")
    ollama_model = get_model(StageName.EXTRACT_INTENT)
    assert ollama_model.model == "qwen2.5:7b"

    monkeypatch.setenv("TRIAGE_MODEL", "kimi:moonshot-v1-8k")
    monkeypatch.setenv("KIMI_API_KEY", "sk-kimi-test-key")
    kimi_model = get_model(StageName.EXTRACT_INTENT)
    assert isinstance(kimi_model, ChatOpenAI)
    assert kimi_model.model_name == "moonshot-v1-8k"
    assert kimi_model.openai_api_base == "https://api.moonshot.cn/v1"

    monkeypatch.delenv("KIMI_API_KEY", raising=False)
    with pytest.raises(ValueError, match="KIMI_API_KEY"):
        get_model(StageName.EXTRACT_INTENT)

    monkeypatch.setenv("TRIAGE_MODEL", "openrouter:nvidia/nemotron-3-ultra-550b-a55b:free")
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or-test-key")
    openrouter_model = get_model(StageName.EXTRACT_INTENT)
    assert isinstance(openrouter_model, ChatOpenAI)
    assert openrouter_model.model_name == "nvidia/nemotron-3-ultra-550b-a55b:free"
    assert openrouter_model.openai_api_base == "https://openrouter.ai/api/v1"

    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    with pytest.raises(ValueError, match="OPENROUTER_API_KEY"):
        get_model(StageName.EXTRACT_INTENT)

    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    with pytest.raises(ValueError, match="GOOGLE_API_KEY or GEMINI_API_KEY"):
        get_model_by_spec("google_genai:gemini-3.8-flash")

    monkeypatch.setenv("GEMINI_API_KEY", "gem-fallback-key")
    gemini_fallback = get_model_by_spec("gemini:gemini-3.8-flash", timeout=45)
    assert "gemini-3.8-flash" in gemini_fallback.model
    assert gemini_fallback.google_api_key.get_secret_value() == "gem-fallback-key"
    assert gemini_fallback.timeout == 45

    bare_openai = get_model_by_spec("gpt-4o-mini")
    assert isinstance(bare_openai, ChatOpenAI)
    assert bare_openai.model_name == "gpt-4o-mini"

    # Per-stage override (e.g. INVESTIGATE_MODEL) takes precedence over TRIAGE_MODEL
    monkeypatch.setenv("TRIAGE_MODEL", "openrouter:prime-intellect/intellect-4:free")
    monkeypatch.setenv("INVESTIGATE_MODEL", "google_genai:gemini-3.5-flash-lite")
    assert resolve_model_name(StageName.EXTRACT_INTENT) == "openrouter:prime-intellect/intellect-4:free"
    assert resolve_model_name(StageName.INVESTIGATE) == "google_genai:gemini-3.5-flash-lite"
    monkeypatch.delenv("INVESTIGATE_MODEL", raising=False)

    with pytest.raises(ValueError, match="Unknown stage"):
        get_model("unknown_stage")


def test_missing_image_file_raises_and_cli_runs(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Missing screenshot raises FileNotFoundError and CLI prints valid ReadingResult JSON."""
    missing_state = create_initial_state(
        BugReportInput(text="Broken modal", image_path=str(tmp_path / "nope.png"))
    )
    dummy_model = _FakeChatModel(
        "gpt-4o",
        ReportSummary(
            page="/",
            expected_behavior="ok",
            actual_behavior="err",
            possible_failure="Modal handler error",
            missing_info=[],
        ),
        {},
    )
    with pytest.raises(FileNotFoundError):
        run_stage1(missing_state, model=dummy_model)

    summary = ReportSummary(
        page="/login",
        expected_behavior="Redirects to /dashboard",
        actual_behavior="Shows 500 error",
        possible_failure="Auth endpoint returns HTTP 500 on valid credentials",
        missing_info=[],
    )
    monkeypatch.setattr(
        "src.orchestrator.models.init_chat_model",
        lambda model, **kwargs: _FakeChatModel(model, summary, {}),
    )
    log_file = tmp_path / "cli.jsonl"
    exit_code = cli_main(["--text", "Login fails with 500", "--log-file", str(log_file)])

    assert exit_code == 0
    stdout_payload = json.loads(capsys.readouterr().out)
    assert stdout_payload["status"] == "complete"
    assert stdout_payload["summary"]["page"] == "/login"
    events = [json.loads(line)["event"] for line in log_file.read_text(encoding="utf-8").splitlines()]
    assert events == ["stage_started", "stage_completed", "usage"]


def test_non_bug_report_halts_before_stage2(tmp_path: Path) -> None:
    """Greetings or feature requests return not_a_bug with proceed_to_stage2=False."""
    capture: dict[str, Any] = {}
    non_bug_summary = ReportSummary(
        is_bug_report=False,
        page="Logo",
        expected_behavior="Make the logo blue",
        actual_behavior="Feature request, not a bug",
        possible_failure="Not a bug report",
        missing_info=[],
    )
    model = _FakeChatModel("gpt-6-luna", non_bug_summary, capture)
    logger = EventLogger(tmp_path / "events.jsonl")
    state = create_initial_state(BugReportInput(text="Can you make the logo blue?"), run_id="run-feat")

    result = run_stage1(state, model=model, logger=logger)

    assert result.status == RunStatus.NOT_A_BUG
    assert result.proceed_to_stage2 is False
    assert state["status"] == RunStatus.NOT_A_BUG


def test_blank_text_and_non_image_fail_before_llm_and_log_failure(tmp_path: Path) -> None:
    """Blank text and non-image attachments raise ValueError before model invocation and log stage_failed."""
    called = {"count": 0}

    class _FailIfCalledModel:
        def with_structured_output(self, schema: Any) -> Any:
            called["count"] += 1
            raise AssertionError("Model should not be called for invalid inputs")

    log_path = tmp_path / "errors.jsonl"
    logger = EventLogger(log_path)

    blank_state = create_initial_state(BugReportInput(text="   "), run_id="run-blank")
    with pytest.raises(ValueError, match="must not be empty"):
        run_stage1(blank_state, model=_FailIfCalledModel(), logger=logger)
    assert blank_state["status"] == RunStatus.FAILED

    bad_file = tmp_path / "notes.md"
    bad_file.write_text("# not an image", encoding="utf-8")
    bad_img_state = create_initial_state(
        BugReportInput(text="Broken button", image_path=str(bad_file)),
        run_id="run-bad-img",
    )
    with pytest.raises(ValueError, match="Unsupported image format"):
        run_stage1(bad_img_state, model=_FailIfCalledModel(), logger=logger)
    assert bad_img_state["status"] == RunStatus.FAILED
    assert called["count"] == 0

    records = [json.loads(line) for line in log_path.read_text(encoding="utf-8").splitlines()]
    assert [r["event"] for r in records] == [
        EventType.STAGE_STARTED.value,
        EventType.STAGE_FAILED.value,
        EventType.STAGE_STARTED.value,
        EventType.STAGE_FAILED.value,
    ]
    assert records[1]["payload"]["error_type"] == "ValueError"
    assert records[3]["payload"]["error_type"] == "ValueError"


def test_model_crash_logs_stage_failed(tmp_path: Path) -> None:
    """Unhandled LLM exceptions set status=FAILED and write a stage_failed record."""

    class _BrokenStructured:
        def invoke(self, messages: list[Any]) -> Any:
            raise RuntimeError("API timeout")

    class _BrokenModel:
        def with_structured_output(self, schema: Any) -> _BrokenStructured:
            return _BrokenStructured()

    log_path = tmp_path / "crash.jsonl"
    logger = EventLogger(log_path)
    state = create_initial_state(BugReportInput(text="Signup fails"), run_id="run-crash")

    with pytest.raises(RuntimeError, match="API timeout"):
        run_stage1(state, model=_BrokenModel(), logger=logger)

    assert state["status"] == RunStatus.FAILED
    records = [json.loads(line) for line in log_path.read_text(encoding="utf-8").splitlines()]
    assert [r["event"] for r in records] == [
        EventType.STAGE_STARTED.value,
        EventType.STAGE_FAILED.value,
    ]
    payload = records[1]["payload"]
    assert (payload["error_type"], payload["error"]) == ("RuntimeError", "API timeout")
    assert "Traceback (most recent call last):" in payload["traceback"]
