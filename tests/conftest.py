"""Shared pytest fixtures."""

import os
import sys

import pytest

from src.orchestrator.models import MODEL_ENV_VARS
from src.sandbox import launch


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


@pytest.fixture(autouse=True)
def _tests_never_depend_on_who_runs_them(monkeypatch: pytest.MonkeyPatch) -> None:
    """Coding agents often run as root, and the sandbox rightly refuses root. No test starts a real container as root."""
    if os.getuid() == 0:
        monkeypatch.setattr(launch, "_default_docker_user", lambda: "1000:1000")


@pytest.fixture(autouse=True)
def _keep_the_crash_printer_inside_one_test(monkeypatch: pytest.MonkeyPatch) -> None:
    """load_keys replaces sys.excepthook, so put the first one back after each test."""
    monkeypatch.setattr(sys, "excepthook", sys.excepthook)
