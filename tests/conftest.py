"""Shared pytest fixtures."""

import pytest


@pytest.fixture(autouse=True)
def _disable_langsmith_tracing_in_tests(monkeypatch: pytest.MonkeyPatch) -> None:
    """Prevent mocked unit tests from sending traces to LangSmith."""
    monkeypatch.setenv("LANGSMITH_TRACING", "false")
    monkeypatch.setenv("LANGCHAIN_TRACING_V2", "false")
