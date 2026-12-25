"""Mocked unit tests for multi-provider model routing and spend guardrails."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pytest

from src.orchestrator import models, reproduce
from src.orchestrator.schemas import BugIntent, BugReportInput, StageName
from src.orchestrator.stage2_schemas import InvestigationFindings, InvestigationSummary
from src.orchestrator.state import create_initial_state
from src.sandbox.results import ReproOutcome, ReproProof

_DISABLE_CASES = ["none", "off", "false", "disabled", "0", "NONE", "Off", "Disabled"]


def _clear_model_env(monkeypatch: pytest.MonkeyPatch) -> None:
    keys = [
        "VISION_MODEL",
        "TRIAGE_MODEL",
        "CODING_MODEL",
        "OPENAI_VISION_MODEL",
        "OPENAI_TRIAGE_MODEL",
        "OPENAI_CODING_MODEL",
        "EXTRACT_INTENT_MODEL",
        "INVESTIGATE_MODEL",
        "REPRODUCE_MODEL",
        "CLASSIFY_MODEL",
        "REFLECT_MODEL",
        "REPRO_FALLBACK_MODEL",
        "PLAN_FIX_MODEL",
    ]
    for key in keys:
        monkeypatch.delenv(key, raising=False)


def _patch_init_chat_model(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, dict[str, Any]]]:
    calls: list[tuple[str, dict[str, Any]]] = []

    def _fake_init(spec: str, **kwargs: Any) -> dict[str, Any]:
        calls.append((spec, kwargs))
        return {"spec": spec, "kwargs": kwargs}

    monkeypatch.setattr(models, "init_chat_model", _fake_init)
    monkeypatch.setenv("GOOGLE_API_KEY", "test-google-key")
    return calls


@pytest.mark.parametrize(
    ("env_var", "stage", "raw_spec", "expected"),
    [
        ("EXTRACT_INTENT_MODEL", StageName.EXTRACT_INTENT, "google_genai:gemini-3.5-flash", "google_genai:gemini-3.5-flash"),
        ("INVESTIGATE_MODEL", StageName.INVESTIGATE, "anthropic:claude-sonnet-5-6", "anthropic:claude-sonnet-5-6"),
        ("REPRODUCE_MODEL", StageName.REPRODUCE, "gemini:gemini-3.5-flash", "google_genai:gemini-3.5-flash"),
        ("CLASSIFY_MODEL", StageName.CLASSIFY, "gpt-6-luna", "openai:gpt-6-luna"),
    ],
)
def test_per_stage_env_overrides(
    monkeypatch: pytest.MonkeyPatch,
    env_var: str,
    stage: StageName,
    raw_spec: str,
    expected: str,
) -> None:
    """Each Stage 1/2 step honors its dedicated `<STAGE>_MODEL` override."""
    _clear_model_env(monkeypatch)
    monkeypatch.setenv(env_var, raw_spec)
    assert models.resolve_model_name(stage) == expected


def test_reflect_model_unset_and_set(monkeypatch: pytest.MonkeyPatch) -> None:
    """REFLECT_MODEL returns default_model when unset and instantiates when set."""
    _clear_model_env(monkeypatch)
    calls = _patch_init_chat_model(monkeypatch)
    sentinel = object()

    assert models.resolve_reflect_model_name() is None
    assert models.get_reflect_model(default_model=sentinel) is sentinel
    assert calls == []

    monkeypatch.setenv("REFLECT_MODEL", "gemini:gemini-3.5-flash")
    assert models.resolve_reflect_model_name() == "google_genai:gemini-3.5-flash"
    built = models.get_reflect_model(default_model=sentinel)
    assert built["spec"] == "google_genai:gemini-3.5-flash"
    assert built["kwargs"]["timeout"] == 60
    assert len(calls) == 1


@pytest.mark.parametrize("sentinel_value", _DISABLE_CASES)
def test_reflect_model_disable_sentinels(monkeypatch: pytest.MonkeyPatch, sentinel_value: str) -> None:
    """REFLECT_MODEL disable sentinels resolve to None and return default_model."""
    _clear_model_env(monkeypatch)
    calls = _patch_init_chat_model(monkeypatch)
    fallback = object()

    monkeypatch.setenv("REFLECT_MODEL", sentinel_value)
    assert models.resolve_reflect_model_name() is None
    assert models.get_reflect_model(default_model=fallback) is fallback
    assert calls == []


@pytest.mark.parametrize("sentinel_value", _DISABLE_CASES)
def test_stronger_repro_model_disable_sentinels(monkeypatch: pytest.MonkeyPatch, sentinel_value: str) -> None:
    """REPRO_FALLBACK_MODEL disable sentinels return None without falling back to PLAN_FIX."""
    _clear_model_env(monkeypatch)
    calls = _patch_init_chat_model(monkeypatch)
    monkeypatch.setenv("REPRODUCE_MODEL", "google_genai:gemini-3.5-flash")
    monkeypatch.setenv("CODING_MODEL", "anthropic:claude-sonnet-5-6")
    monkeypatch.setenv("REPRO_FALLBACK_MODEL", sentinel_value)

    assert models.get_stronger_repro_model("google_genai:gemini-3.5-flash") is None
    assert calls == []


def test_stronger_repro_model_override_distinct_equal_and_default(monkeypatch: pytest.MonkeyPatch) -> None:
    """Fallback escalation honors override, skips identical specs, and defaults to PLAN_FIX."""
    _clear_model_env(monkeypatch)
    calls = _patch_init_chat_model(monkeypatch)
    monkeypatch.setenv("REPRODUCE_MODEL", "google_genai:gemini-3.5-flash")
    monkeypatch.setenv("CODING_MODEL", "anthropic:claude-sonnet-5-6")

    # Equal to primary -> None
    monkeypatch.setenv("REPRO_FALLBACK_MODEL", "gemini:gemini-3.5-flash")
    assert models.get_stronger_repro_model("google_genai:gemini-3.5-flash") is None
    assert calls == []

    # Distinct explicit override -> uses override
    monkeypatch.setenv("REPRO_FALLBACK_MODEL", "openai:gpt-6.1-terra")
    result = models.get_stronger_repro_model("google_genai:gemini-3.5-flash")
    assert result is not None
    model_obj, spec = result
    assert spec == "openai:gpt-6.1-terra"
    assert model_obj["spec"] == "openai:gpt-6.1-terra"

    # Unset override -> falls back to PLAN_FIX (CODING_MODEL)
    monkeypatch.delenv("REPRO_FALLBACK_MODEL", raising=False)
    default_result = models.get_stronger_repro_model("google_genai:gemini-3.5-flash")
    assert default_result is not None
    default_obj, default_spec = default_result
    assert default_spec == "anthropic:claude-sonnet-5-6"
    assert default_obj["spec"] == "anthropic:claude-sonnet-5-6"


def test_run_reproduce_passes_get_reflect_model_when_model_is_none(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """When model is None, run_reproduce wires get_reflect_model() into execute_repro_with_retries."""
    state = create_initial_state(BugReportInput(text="Submit button ignores click"), run_id="run-reflect-route")
    state["intent"] = BugIntent(
        page="/",
        expected_behavior="Opens confirmation dialog",
        actual_behavior="Nothing happens",
        possible_failure="Missing click handler",
        missing_info=[],
    )
    state["scratchpad"]["investigation"] = InvestigationSummary(
        findings=InvestigationFindings(
            guilty_files=["src/Form.tsx"],
            route="/",
            selectors=["#submit"],
            repro_hypothesis="Click #submit and verify dialog",
        ),
        reason="Located button handler.",
    ).model_dump(mode="json")

    fake_primary = object()
    fake_reflect = object()
    captured: dict[str, Any] = {}

    monkeypatch.setattr(reproduce, "resolve_model_name", lambda stage: "google_genai:gemini-3.5-flash")
    monkeypatch.setattr(reproduce, "get_model", lambda stage: fake_primary)
    monkeypatch.setattr(reproduce, "get_stronger_repro_model", lambda primary_spec=None: None)
    monkeypatch.setattr(reproduce, "get_reflect_model", lambda default_model=None: fake_reflect)

    def _fake_execute(*args: Any, **kwargs: Any) -> ReproProof:
        captured["llm"] = args[4]
        captured["reflect_model"] = kwargs["reflect_model"]
        captured["fallback_model"] = kwargs["fallback_model"]
        return ReproProof(
            outcome=ReproOutcome.ASSERTION_FAILED,
            exit_code=1,
            error="Dialog hidden",
            repro_script_path=str(tmp_path / "attempt_1" / "repro.py"),
            artifacts_dir=str(tmp_path / "attempt_1" / "artifacts"),
            attempt=1,
        )

    monkeypatch.setattr(reproduce, "execute_repro_with_retries", _fake_execute)

    proof = reproduce.run_reproduce(state, "http://app:4173/", tmp_path, model=None)
    assert proof.outcome == ReproOutcome.ASSERTION_FAILED
    assert captured["llm"] is fake_primary
    assert captured["reflect_model"] is fake_reflect
    assert captured["fallback_model"] is None


def test_structured_output_uses_json_schema_for_anthropic(monkeypatch: pytest.MonkeyPatch) -> None:
    """ChatAnthropic instances route through method='json_schema'; others keep default call."""
    from langchain_anthropic import ChatAnthropic

    recorded: list[tuple[Any, dict[str, Any]]] = []

    class _FakeAnthropic(ChatAnthropic):
        def with_structured_output(self, schema: Any, **kwargs: Any) -> Any:
            recorded.append((schema, kwargs))
            return "anthropic-wrapped"

    class _FakeOther:
        def with_structured_output(self, schema: Any, **kwargs: Any) -> Any:
            recorded.append((schema, kwargs))
            return "other-wrapped"

    anthropic_llm = _FakeAnthropic(model="claude-sonnet-5-6", api_key="test-key")
    other_llm = _FakeOther()

    assert models.structured_output(anthropic_llm, BugIntent) == "anthropic-wrapped"
    assert models.structured_output(other_llm, BugIntent) == "other-wrapped"
    assert recorded == [
        (BugIntent, {"method": "json_schema"}),
        (BugIntent, {}),
    ]


def test_unusable_default_fallback_is_skipped_but_explicit_one_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    """A missing key for a fallback nobody asked for must not stop a run."""
    for name in ("OPENAI_API_KEY", "OPENAI_ADMIN_KEY", "CODING_MODEL", "OPENAI_CODING_MODEL", "REPRO_FALLBACK_MODEL"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("TRIAGE_MODEL", "openrouter:x/y")
    assert models.get_stronger_repro_model() is None
    monkeypatch.setenv("REPRO_FALLBACK_MODEL", "openai:gpt-6.1-terra")
    with pytest.raises(Exception):
        models.get_stronger_repro_model()


def test_model_presets_and_env_example_hygiene() -> None:
    """Keep retired presets out of models.py and .env.example synced with current runtime."""
    repo_root = Path(__file__).resolve().parent.parent
    models_text = (repo_root / "src" / "orchestrator" / "models.py").read_text(encoding="utf-8")
    env_example_text = (repo_root / ".env.example").read_text(encoding="utf-8")

    retired_ids = (
        "moonshot-v1-8k",
        "moonshot-v1-32k",
        "llama-3.3-70b-versatile",
        "gpt-4.1",
        "claude-haiku-4-5",
        "claude-sonnet-4-6",
    )
    assert [model_id for model_id in retired_ids if model_id in models_text] == []

    assert "MODAL_TOKEN_" not in env_example_text
    assert re.search(r"^\s*#?\s*PLAYWRIGHT_SANDBOX_IMAGE\s*=", env_example_text, re.MULTILINE)
    assert re.search(r"^\s*#?\s*PLAYWRIGHT_DOCKER_NETWORK\s*=", env_example_text, re.MULTILINE)
    assert "config/models.env" in env_example_text
