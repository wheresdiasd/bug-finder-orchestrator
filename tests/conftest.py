"""Shared pytest fixtures."""

import os

import pytest

from src.sandbox import launch


@pytest.fixture(autouse=True)
def _disable_langsmith_tracing_in_tests(monkeypatch: pytest.MonkeyPatch) -> None:
    """Prevent mocked unit tests from sending traces to LangSmith."""
    monkeypatch.setenv("LANGSMITH_TRACING", "false")
    monkeypatch.setenv("LANGCHAIN_TRACING_V2", "false")


@pytest.fixture(autouse=True)
def _tests_never_depend_on_who_runs_them(monkeypatch: pytest.MonkeyPatch) -> None:
    """Coding agents often run as root, and the sandbox rightly refuses root. No test starts a real container as root."""
    if os.getuid() == 0:
        monkeypatch.setattr(launch, "_default_docker_user", lambda: "1000:1000")
