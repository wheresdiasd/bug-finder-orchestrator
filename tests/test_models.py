"""Mocked unit tests for multi-provider model routing and spend guardrails."""

from __future__ import annotations

import os
import re
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from src.orchestrator import models
from src.orchestrator.schemas import ReportSummary, StageName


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
    monkeypatch.setenv(env_var, raw_spec)
    assert models.resolve_model_name(stage) == expected


def test_model_env_vars_cover_every_stage_and_models_env() -> None:
    """MODEL_ENV_VARS covers every StageName and config/models.env key, and conftest clears them."""
    env_vars = set(models.MODEL_ENV_VARS)
    assert {f"{stage.value.upper()}_MODEL" for stage in StageName} <= env_vars

    models_env_path = Path(__file__).resolve().parent.parent / "config" / "models.env"
    models_env_keys = {
        line.split("=", 1)[0].strip()
        for line in models_env_path.read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    }
    assert models_env_keys
    assert models_env_keys <= env_vars
    assert [var for var in models.MODEL_ENV_VARS if os.getenv(var) is not None] == []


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

    assert models.structured_output(anthropic_llm, ReportSummary) == "anthropic-wrapped"
    assert models.structured_output(other_llm, ReportSummary) == "other-wrapped"
    assert recorded == [
        (ReportSummary, {"method": "json_schema"}),
        (ReportSummary, {}),
    ]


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


def test_ask_parses_the_answer_and_refuses_none() -> None:
    """ask() returns the schema's own type: an instance as it is and a dict parsed. No answer is an error."""
    summary = ReportSummary(page="/", expected_behavior="e", actual_behavior="a", possible_failure="p")
    answers: list[Any] = [summary, summary.model_dump(), None]

    class _Model:
        def with_structured_output(self, schema: Any, **kwargs: Any) -> Any:
            return SimpleNamespace(invoke=lambda messages: answers.pop(0))

    model: Any = _Model()
    assert models.ask(model, ReportSummary, [], who="Stage 1 model") is summary
    assert models.ask(model, ReportSummary, [], who="Stage 1 model") == summary
    with pytest.raises(RuntimeError, match=r"^Stage 1 model returned no structured ReportSummary\.$"):
        models.ask(model, ReportSummary, [], who="Stage 1 model")
