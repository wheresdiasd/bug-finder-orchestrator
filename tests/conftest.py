"""Shared pytest fixtures."""

import pytest

from src.orchestrator.models import MODEL_ENV_VARS


@pytest.fixture(autouse=True)
def _disable_langsmith_tracing_in_tests(monkeypatch: pytest.MonkeyPatch) -> None:
    """Prevent mocked unit tests from sending traces to LangSmith."""
    monkeypatch.setenv("LANGSMITH_TRACING", "false")
    monkeypatch.setenv("LANGCHAIN_TRACING_V2", "false")


@pytest.fixture(autouse=True)
def _clear_model_env_in_tests(monkeypatch: pytest.MonkeyPatch) -> None:
    """Isolate tests from tier and per-stage model env vars set in the caller shell."""
    for var in MODEL_ENV_VARS:
        monkeypatch.delenv(var, raising=False)
