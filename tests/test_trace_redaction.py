"""Offline wire-level tests proving LangSmith traces redact secrets and image data."""

from __future__ import annotations

import base64
import json
import threading
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import langsmith
import pytest
import requests
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langchain_core.runnables import RunnableLambda
from langsmith import run_trees as rt
from langsmith import tracing_context
from langsmith import utils as ls_utils

from prompt_checks.run_checks import main as checks_main
from src.orchestrator.cli import _run_pipeline
from src.orchestrator.schemas import BugIntent, BugReportInput
from src.orchestrator.stage1_intent import run_stage1
from src.orchestrator.stage2_repro import run_stage2
from src.orchestrator.stage2_schemas import (
    CodeCause,
    CodeQuote,
    DiagnosticReport,
    PagePlan,
    ProofMatch,
    Step,
    StepAction,
    TriageTag,
    WayIn,
)
from src.orchestrator.state import create_initial_state
from src.orchestrator.tracing import IMAGE_HIDDEN, redact_trace
from src.sandbox.docker_runner import run_in_docker
from src.sandbox.results import PageEvidence, ReproOutcome, ReproProof
from src.sandbox.script_validator import ValidatedScript

FAKE_GH_TOKEN = "ghp_" + "AbCd1234EfGh5678IjKl9012MnOp3456QrSt"
FAKE_OPENAI_KEY = "sk-" + "ZyXw9876VuTs5432RqPo1098NmLk7654"
FAKE_OWN_SECRET = "made-up-runtime-secret-value-98765"
FAKE_LS_KEY = "lsv2_pt_" + "a1b2c3d4" * 4 + "_fake"


@dataclass
class FakeLangSmithTransport:
    """In-process transport capturing every HTTP request the real LangSmith client sends."""

    use_multipart: bool = False
    requests: list[tuple[str, str, bytes]] = field(default_factory=list)
    _lock: threading.Lock = field(default_factory=threading.Lock)

    def send(self, session: requests.Session, request: requests.PreparedRequest, **kwargs: Any) -> requests.Response:
        body = request.body
        if isinstance(body, bytes):
            body_bytes = body
        elif isinstance(body, str):
            body_bytes = body.encode("utf-8")
        elif body is not None:
            body_bytes = body.read()
        else:
            body_bytes = b""

        url = request.url or ""
        method = request.method or ""
        with self._lock:
            self.requests.append((method, url, body_bytes))

        resp = requests.Response()
        resp.request = request
        resp.url = url
        resp.status_code = 200
        if url.endswith("/info"):
            resp._content = json.dumps(
                {
                    "version": "0.1.0",
                    "batch_ingest_config": {
                        "use_multipart_endpoint": self.use_multipart,
                        "size_limit": 100,
                        "scale_up_nthreads_limit": 1,
                        "scale_up_qsize_trigger": 1000,
                        "scale_down_nempty_trigger": 4,
                    },
                    "instance_flags": {"zstd_compression_enabled": False},
                }
            ).encode("utf-8")
        else:
            resp._content = b"{}"
        return resp

    def flush(self) -> None:
        if rt._CLIENT is not None:
            rt._CLIENT.flush(timeout=5)

    def trace_posts(self) -> list[tuple[str, str, str]]:
        self.flush()
        with self._lock:
            return [
                (method, url, body.decode("utf-8", errors="replace"))
                for method, url, body in self.requests
                if method == "POST"
            ]

    def all_trace_text(self) -> str:
        return "\n".join(body for _, _, body in self.trace_posts())

    def all_runs(self) -> list[dict[str, Any]]:
        runs: list[dict[str, Any]] = []
        for _, _, body in self.trace_posts():
            data = json.loads(body)
            for key in ("post", "patch"):
                runs.extend(data.get(key, []))
        return runs


@pytest.fixture()
def langsmith_wire(monkeypatch: pytest.MonkeyPatch) -> Iterator[FakeLangSmithTransport]:
    """Enable LangSmith tracing against an in-process fake transport with zero network calls."""
    if rt._CLIENT is not None:
        rt._CLIENT.cleanup(timeout=5)
    langsmith.configure(client=None)

    transport = FakeLangSmithTransport()
    monkeypatch.setattr(
        requests.Session,
        "send",
        lambda session, request, **kwargs: transport.send(session, request, **kwargs),
    )
    monkeypatch.setenv("LANGSMITH_TRACING", "true")
    monkeypatch.setenv("LANGCHAIN_TRACING_V2", "true")
    monkeypatch.setenv("LANGSMITH_API_KEY", FAKE_LS_KEY)
    monkeypatch.setenv("LANGSMITH_ENDPOINT", "https://langsmith.invalid")
    monkeypatch.setenv("LANGSMITH_PROJECT", "trace-redaction-test")
    monkeypatch.setenv("TEST_RUNTIME_SECRET", FAKE_OWN_SECRET)
    ls_utils.get_env_var.cache_clear()
    try:
        yield transport
    finally:
        if rt._CLIENT is not None:
            rt._CLIENT.cleanup(timeout=5)
        langsmith.configure(client=None)
        monkeypatch.undo()
        ls_utils.get_env_var.cache_clear()


class _TracingFakeChatModel(BaseChatModel):
    """Fake BaseChatModel that triggers real LangChainTracer callbacks without network calls."""

    structured_handler: Callable[[type[Any], Any], Any] | None = None
    reply_text: str = "ok"
    raise_error: str | None = None
    tool_calls_once: list[dict[str, Any]] = []
    seen_messages: list[list[BaseMessage]] = []
    _tool_called: bool = False
    _tools_bound: bool = False

    @property
    def _llm_type(self) -> str:
        return "fake-tracing-chat"

    def bind_tools(self, tools: Any, **kwargs: Any) -> _TracingFakeChatModel:
        self._tools_bound = True
        return self

    def _generate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: Any = None,
        **kwargs: Any,
    ) -> ChatResult:
        self.seen_messages.append(list(messages))
        if self.raise_error is not None:
            raise RuntimeError(self.raise_error)
        if self._tools_bound and self.tool_calls_once and not self._tool_called:
            self._tool_called = True
            return ChatResult(
                generations=[ChatGeneration(message=AIMessage(content="", tool_calls=self.tool_calls_once))]
            )
        return ChatResult(generations=[ChatGeneration(message=AIMessage(content=self.reply_text))])

    def with_structured_output(self, schema: type[Any], **kwargs: Any) -> Any:
        def _invoke(messages: Any, config: Any = None) -> Any:
            self.invoke(messages, config=config)
            assert self.structured_handler is not None
            return self.structured_handler(schema, messages)

        return RunnableLambda(_invoke)


def test_stage1_traceable_nested_model_and_metadata_redact_secrets(langsmith_wire: FakeLangSmithTransport) -> None:
    """@traceable stage, nested chat model runs, inputs, outputs, and metadata all redact secrets."""
    model = _TracingFakeChatModel(
        reply_text=f"Model saw {FAKE_GH_TOKEN} and {FAKE_OWN_SECRET}",
        structured_handler=lambda schema, _msgs: schema(
            is_bug_report=True,
            page="/checkout",
            expected_behavior="Discount applies",
            actual_behavior=f"Fails with {FAKE_GH_TOKEN} and {FAKE_OWN_SECRET}",
            possible_failure=f"Broken handler using {FAKE_OPENAI_KEY}",
        ),
    )
    state = create_initial_state(
        BugReportInput(text=f"Checkout fails when header has {FAKE_GH_TOKEN} and {FAKE_OWN_SECRET}")
    )

    with tracing_context(
        metadata={"secret_tag": f"meta {FAKE_GH_TOKEN} {FAKE_OWN_SECRET}"},
        tags=[f"tag-{FAKE_OPENAI_KEY}"],
    ):
        result = run_stage1(state, model=model)

    assert result.proceed_to_stage2 is True

    runs = langsmith_wire.all_runs()
    names = {r.get("name") for r in runs}
    run_types = {r.get("run_type") for r in runs}
    assert "stage1_extract_intent" in names
    assert "llm" in run_types

    wire_text = langsmith_wire.all_trace_text()
    assert FAKE_GH_TOKEN not in wire_text
    assert FAKE_OWN_SECRET not in wire_text
    assert FAKE_OPENAI_KEY not in wire_text
    assert "[hidden]" in wire_text

    # Verify metadata and tags on emitted runs were redacted rather than dropped or raw.
    metas = [json.dumps((r.get("extra") or {}).get("metadata") or {}) for r in runs]
    assert any("secret_tag" in m and "[hidden]" in m for m in metas)
    tags = [t for r in runs for t in (r.get("tags") or [])]
    assert any(t == "tag-[hidden]" for t in tags)


def test_error_path_redacts_secrets_in_nested_model_and_traceable_errors(
    langsmith_wire: FakeLangSmithTransport,
) -> None:
    """Exceptions carrying secrets are redacted in both nested LLM and outer @traceable error fields."""
    model = _TracingFakeChatModel(
        raise_error=f"Upstream 401 echoing {FAKE_GH_TOKEN} and {FAKE_OWN_SECRET}",
    )
    state = create_initial_state(BugReportInput(text=f"Trigger error with {FAKE_OPENAI_KEY}"))

    with pytest.raises(RuntimeError, match="Upstream 401"):
        run_stage1(state, model=model)

    runs = langsmith_wire.all_runs()
    error_runs = [r for r in runs if r.get("error")]
    assert error_runs, "Expected error runs to be captured on the wire"
    assert any(r.get("name") == "stage1_extract_intent" for r in error_runs)
    assert any(r.get("run_type") == "llm" for r in error_runs)

    wire_text = langsmith_wire.all_trace_text()
    assert FAKE_GH_TOKEN not in wire_text
    assert FAKE_OWN_SECRET not in wire_text
    assert FAKE_OPENAI_KEY not in wire_text
    assert all("[hidden]" in str(r["error"]) for r in error_runs)


def test_stage1_screenshot_reaches_model_but_not_langsmith_traces(
    langsmith_wire: FakeLangSmithTransport, tmp_path: Path
) -> None:
    """Vision model still receives the real base64 screenshot, while traces omit all image bytes."""
    image_bytes = b"\x89PNG\r\n\x1a\n" + b"SENSITIVE_SCREENSHOT_PIXELS_12345" * 8
    image_b64 = base64.b64encode(image_bytes).decode("ascii")
    image_path = tmp_path / "report.png"
    image_path.write_bytes(image_bytes)

    model = _TracingFakeChatModel(
        reply_text="Saw screenshot",
        structured_handler=lambda schema, _msgs: schema(
            is_bug_report=True,
            page="/settings",
            expected_behavior="Button works",
            actual_behavior="Button does nothing",
            possible_failure="Missing handler",
        ),
    )
    state = create_initial_state(BugReportInput(text="Button broken", image_path=str(image_path)))
    run_stage1(state, model=model)

    # The model itself must still receive the real screenshot data URI.
    assert model.seen_messages
    human_content = model.seen_messages[0][1].content
    assert isinstance(human_content, list)
    assert any(
        isinstance(block, dict)
        and block.get("type") == "image_url"
        and image_b64 in str((block.get("image_url") or {}).get("url", ""))
        for block in human_content
    )

    # Traces sent to LangSmith must contain zero bytes of the screenshot.
    wire_text = langsmith_wire.all_trace_text()
    assert wire_text, "Expected traces to be emitted"
    assert image_b64 not in wire_text
    assert "data:image/png;base64," not in wire_text
    assert "[image hidden]" in wire_text


def test_stage2_page_evidence_response_bodies_and_repo_source_redact_secrets(
    langsmith_wire: FakeLangSmithTransport, tmp_path: Path
) -> None:
    """Stage 2 traces redact secrets across page evidence, response bodies, sandbox tool, and read_file tool."""
    (tmp_path / "feature_map.md").write_text(
        "# Feature map\n- Route `/`: button `#pay` (`Pay`), text `#status`\n",
        encoding="utf-8",
    )
    secret_source_line = f'const API_SECRET = "{FAKE_GH_TOKEN}"; // {FAKE_OWN_SECRET}'
    (tmp_path / "pay.js").write_text(
        f"{secret_source_line}\nfunction onPayClick() {{ return null; }}\n",
        encoding="utf-8",
    )

    def _structured(schema: type[Any], _msgs: Any) -> Any:
        if schema is PagePlan:
            return PagePlan(
                ways_in=[WayIn(label="direct", route="/", steps=[])],
                then=[
                    Step(action=StepAction.CLICK, name="#pay"),
                    Step(action=StepAction.TEXT, name="#status", value="Paid"),
                ],
            )
        if schema is DiagnosticReport:
            return DiagnosticReport(
                proof_match=ProofMatch.SAME_FAILURE,
                triage_tag=TriageTag.UI_FUNCTIONAL,
                confidence=0.95,
                evidence_summary=f"API echoed {FAKE_OPENAI_KEY} and {FAKE_OWN_SECRET}",
            )
        if schema is CodeCause:
            return CodeCause(
                causes=[CodeQuote(file="pay.js", quote="function onPayClick() { return null; }", why="No-op click")]
            )
        raise AssertionError(f"Unexpected schema {schema}")

    model = _TracingFakeChatModel(
        reply_text=f"Inspected pay.js containing {FAKE_GH_TOKEN}",
        structured_handler=_structured,
        tool_calls_once=[
            {"name": "read_file", "args": {"file_path": "/pay.js"}, "id": "call_read_pay", "type": "tool_call"}
        ],
    )

    def _fake_runner(target_url: str, attempt_dir: Path, script: ValidatedScript) -> ReproProof:
        return ReproProof(
            outcome=ReproOutcome.ASSERTION_FAILED,
            exit_code=1,
            error=f"AssertionError with {FAKE_GH_TOKEN}",
            repro_script_path=str(attempt_dir / "repro.py"),
            artifacts_dir=str(attempt_dir / "artifacts"),
            console_errors=[{"type": "error", "text": f"console leaked {FAKE_OWN_SECRET}"}],
            network_errors=[{"status": 500, "url": f"/api/pay?key={FAKE_OPENAI_KEY}"}],
            page_evidence=PageEvidence(
                page_url=target_url,
                network_responses=[
                    {
                        "status": 500,
                        "url": "/api/pay",
                        "body_snippet": json.dumps({"token": FAKE_GH_TOKEN, "secret": FAKE_OWN_SECRET}),
                    }
                ],
                aria_snapshot=f"- alert: token {FAKE_OPENAI_KEY}",
            ),
            failing_line=len(str(script).splitlines()),
            failing_statement='expect(page.locator("#status")).to_contain_text("Paid")',
        )

    state = create_initial_state(BugReportInput(text=f"Pay fails with {FAKE_GH_TOKEN}"))
    state["intent"] = BugIntent(
        is_bug_report=True,
        page="/",
        expected_behavior="Status shows Paid",
        actual_behavior=f"Fails with {FAKE_OWN_SECRET}",
        possible_failure="Broken click handler",
    )

    result = run_stage2(
        state,
        repo_root=tmp_path,
        target_url="http://127.0.0.1:5173/",
        artifacts_dir=tmp_path / "artifacts",
        model=model,
        runner_fn=_fake_runner,
    )
    assert result.proceed_to_stage3 is True

    runs = langsmith_wire.all_runs()
    names = {r.get("name") for r in runs}
    assert {"stage2_repro_classify", "stage2_reproduce", "stage2_classify", "stage2_investigate", "read_file"} <= names

    wire_text = langsmith_wire.all_trace_text()
    assert FAKE_GH_TOKEN not in wire_text
    assert FAKE_OWN_SECRET not in wire_text
    assert FAKE_OPENAI_KEY not in wire_text
    assert "[hidden]" in wire_text
    assert "docker_playwright_sandbox" in names


def test_multipart_ingestion_also_redacts_secrets(langsmith_wire: FakeLangSmithTransport) -> None:
    """Redaction applies equally when the LangSmith server advertises multipart ingestion."""
    langsmith_wire.use_multipart = True
    model = _TracingFakeChatModel(
        reply_text=f"Reply {FAKE_GH_TOKEN}",
        structured_handler=lambda schema, _msgs: schema(
            is_bug_report=True,
            page="/",
            expected_behavior="Works",
            actual_behavior=f"Broken {FAKE_OWN_SECRET}",
            possible_failure="Bug",
        ),
    )
    state = create_initial_state(BugReportInput(text=f"Report with {FAKE_GH_TOKEN} and {FAKE_OWN_SECRET}"))
    run_stage1(state, model=model)

    posts = langsmith_wire.trace_posts()
    assert any("/runs/multipart" in url for _, url, _ in posts)
    wire_text = "\n".join(body for _, _, body in posts)
    assert FAKE_GH_TOKEN not in wire_text
    assert FAKE_OWN_SECRET not in wire_text
    assert "[hidden]" in wire_text


def test_prompt_checks_local_uploads_nothing_even_when_tracing_is_enabled(
    langsmith_wire: FakeLangSmithTransport,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`prompt_checks --local` emits zero HTTP requests to LangSmith even when LANGSMITH_TRACING=true."""
    model = _TracingFakeChatModel(
        reply_text="ok",
        structured_handler=lambda schema, _msgs: schema(
            is_bug_report=True,
            page="/checkout",
            expected_behavior="Discount applies",
            actual_behavior="Total stays $100",
            possible_failure="Promo bug",
        ),
    )
    monkeypatch.setattr("prompt_checks.run_checks.get_model_by_spec", lambda _spec: model)

    rc = checks_main(["--prompt", "extract_bug_intent", "--local", "--limit", "1", "--model", "openai:fake"])
    assert rc == 0

    plan_model = _TracingFakeChatModel(
        reply_text="ok",
        structured_handler=lambda schema, _msgs: schema(ways_in=[], then=[], cannot_test="Not in map"),
    )
    monkeypatch.setattr("prompt_checks.run_checks.get_model_by_spec", lambda _spec: plan_model)
    rc_plan = checks_main(["--prompt", "plan_page_steps", "--local", "--limit", "1", "--model", "openai:fake"])
    assert rc_plan == 0

    langsmith_wire.flush()
    assert langsmith_wire.requests == []


def test_cli_pipeline_redacts_top_level_and_nested_runs(
    langsmith_wire: FakeLangSmithTransport, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Top-level bug_finder_run trace and nested Stage 1 model runs redact secrets on the wire."""
    model = _TracingFakeChatModel(
        reply_text=f"saw {FAKE_OWN_SECRET}",
        structured_handler=lambda schema, _msgs: schema(
            is_bug_report=False,
            page="/",
            expected_behavior="N/A",
            actual_behavior=f"Question with {FAKE_GH_TOKEN}",
            possible_failure="",
        ),
    )
    monkeypatch.setattr("src.orchestrator.stage1_intent.get_model", lambda *_a, **_kw: model)
    state = create_initial_state(BugReportInput(text=f"Help with {FAKE_GH_TOKEN} and {FAKE_OWN_SECRET}"))

    output = _run_pipeline(state, repo_path=None, target_url=None, artifacts_dir=".artifacts", logger=None)
    assert isinstance(output, str)

    runs = langsmith_wire.all_runs()
    assert {"bug_finder_run", "stage1_extract_intent"} <= {r.get("name") for r in runs}
    wire_text = langsmith_wire.all_trace_text()
    assert FAKE_GH_TOKEN not in wire_text
    assert FAKE_OWN_SECRET not in wire_text
    assert "[hidden]" in wire_text


def test_redact_trace_strips_all_inline_image_block_shapes(monkeypatch: pytest.MonkeyPatch) -> None:
    """redact_trace removes base64 image data across OpenAI, Anthropic, Gemini, and raw data-URI shapes."""
    monkeypatch.setenv("TEST_IMG_SECRET", FAKE_OWN_SECRET)
    payload = {
        "openai_dict": {"type": "image_url", "image_url": {"url": "data:image/png;base64,AAAA1111=="}},
        "openai_str": {"type": "image_url", "image_url": "data:image/webp;base64,BBBB2222=="},
        "lc_v1": {"type": "image", "base64": "CCCC3333==", "mime_type": "image/jpeg"},
        "anthropic": {
            "type": "image",
            "source": {"type": "base64", "media_type": "image/png", "data": "DDDD4444=="},
        },
        "gemini": {"inline_data": {"mime_type": "image/png", "data": "EEEE5555=="}},
        "embedded": f"html <img src='data:image/gif;base64,FFFF6666=='> and {FAKE_OWN_SECRET}",
        "plain": {"text": "normal text", "count": 3},
    }
    cleaned = redact_trace(payload)
    assert cleaned["openai_dict"]["image_url"]["url"] == IMAGE_HIDDEN
    assert cleaned["openai_str"]["image_url"] == IMAGE_HIDDEN
    assert cleaned["lc_v1"]["base64"] == IMAGE_HIDDEN
    assert cleaned["anthropic"]["source"]["data"] == IMAGE_HIDDEN
    assert cleaned["gemini"]["inline_data"]["data"] == IMAGE_HIDDEN
    assert cleaned["embedded"] == f"html <img src='{IMAGE_HIDDEN}'> and [hidden]"
    assert cleaned["plain"] == {"text": "normal text", "count": 3}


def test_standalone_run_in_docker_emits_no_langsmith_traces(
    langsmith_wire: FakeLangSmithTransport, tmp_path: Path
) -> None:
    """Calling sandbox run_in_docker directly never uploads unredacted traces to LangSmith."""
    attempt_dir = tmp_path / "attempt_1"

    def _fake_cmd(cmd: list[str], **kwargs: Any) -> Any:
        artifacts = attempt_dir / "artifacts"
        (artifacts / "result.json").write_text('{"exit_code": 1}', encoding="utf-8")
        (artifacts / "error.txt").write_text(f"AssertionError {FAKE_GH_TOKEN}", encoding="utf-8")
        return SimpleNamespace(returncode=1, stdout="", stderr="")

    proof = run_in_docker(
        "http://127.0.0.1:5173/",
        attempt_dir,
        ValidatedScript("def repro(page, target_url):\n    pass\n"),
        run_cmd=_fake_cmd,
    )
    assert proof.outcome == ReproOutcome.ASSERTION_FAILED
    langsmith_wire.flush()
    assert langsmith_wire.requests == []
