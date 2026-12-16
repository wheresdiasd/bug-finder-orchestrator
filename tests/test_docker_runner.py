"""Unit tests for Docker sandbox command hardening, exit codes, and container_entry."""

from __future__ import annotations

import subprocess
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from playwright.sync_api import Error as PlaywrightError

from src.orchestrator.stage2_schemas import ReproOutcome
from src.sandbox.container_entry import (
    EXIT_ASSERTION_FAILED,
    EXIT_ENV_ERROR,
    EXIT_SCRIPT_ERROR,
    _classify_exception,
    run_container_repro,
)
from src.sandbox.docker_runner import build_docker_command, run_in_docker


def test_build_docker_command_enforces_lockdown_and_forbids_host_network(tmp_path: Path) -> None:
    """Docker command enforces read-only, cap-drop, non-root, resource caps, and no host network."""
    cmd = build_docker_command("http://app:8000/", tmp_path, docker_network="run-net-1")
    assert cmd[:3] == ["docker", "run", "--rm"]
    assert "--read-only" in cmd
    assert "--cap-drop=ALL" in cmd
    assert "--user" in cmd and cmd[cmd.index("--user") + 1] == "pwuser"
    assert "--memory=2g" in cmd
    assert "--cpus=1" in cmd
    assert any(arg.startswith("/tmp:") for arg in cmd)
    assert "--network" in cmd and cmd[cmd.index("--network") + 1] == "run-net-1"
    assert "--network=host" not in cmd
    assert not any(".env" in arg or "OPENAI_API_KEY" in arg for arg in cmd)

    with pytest.raises(ValueError, match="--network=host"):
        build_docker_command("http://app:8000/", tmp_path, docker_network="host")


@pytest.mark.parametrize(
    ("exit_code", "expected_outcome"),
    [
        (0, ReproOutcome.PASSED),
        (1, ReproOutcome.ASSERTION_FAILED),
        (2, ReproOutcome.SCRIPT_ERROR),
        (3, ReproOutcome.ENV_ERROR),
        (125, ReproOutcome.ENV_ERROR),
        (137, ReproOutcome.ENV_ERROR),
    ],
)
def test_run_in_docker_maps_exit_codes_and_reads_artifacts(
    tmp_path: Path, exit_code: int, expected_outcome: ReproOutcome
) -> None:
    """Exit codes 0/1/2/3 map strictly to ReproOutcome and unexpected codes map to env_error."""
    attempt_dir = tmp_path / "attempt_1"

    def _fake_run(cmd: list[str], **kwargs: Any) -> Any:
        artifacts = attempt_dir / "artifacts"
        (artifacts / "console.json").write_text('[{"type": "error", "text": "boom"}]', encoding="utf-8")
        (artifacts / "network_errors.json").write_text('[{"status": 500, "url": "/api"}]', encoding="utf-8")
        if exit_code in (0, 1, 2, 3):
            (artifacts / "result.json").write_text(f'{{"exit_code": {exit_code}}}', encoding="utf-8")
        if exit_code in (1, 2):
            (artifacts / "failure.png").write_bytes(b"\x89PNG\r\n\x1a\n")
            (artifacts / "error.txt").write_text("AssertionError: expected $80.00", encoding="utf-8")
        (artifacts / "trace.zip").write_bytes(b"PK\x03\x04")
        return SimpleNamespace(returncode=exit_code, stdout="", stderr="stderr detail")

    proof = run_in_docker("http://demo:8000/", attempt_dir, "def repro(page, url): pass\n", run_cmd=_fake_run)

    assert proof.outcome == expected_outcome
    assert proof.exit_code == exit_code
    assert Path(proof.repro_script_path).is_file()
    assert len(proof.console_errors) == 1
    assert len(proof.network_errors) == 1
    assert proof.trace_path == str(attempt_dir / "artifacts" / "trace.zip")
    if exit_code in (1, 2):
        assert proof.failure_screenshot_path == str(attempt_dir / "artifacts" / "failure.png")
    else:
        assert proof.failure_screenshot_path is None


def test_run_in_docker_maps_timeout_and_oserror_to_env_error(tmp_path: Path) -> None:
    """Container timeout and missing docker binary always map to env_error (never assertion_failed)."""
    def _timeout(cmd: list[str], **kwargs: Any) -> Any:
        raise subprocess.TimeoutExpired(cmd=cmd, timeout=60)

    proof_to = run_in_docker("http://demo:8000/", tmp_path / "a1", "def repro(p, u): pass", run_cmd=_timeout)
    assert proof_to.outcome == ReproOutcome.ENV_ERROR
    assert proof_to.exit_code == 3
    assert "timed out" in (proof_to.error or "").lower()

    def _oserror(cmd: list[str], **kwargs: Any) -> Any:
        raise FileNotFoundError("docker not found")

    proof_err = run_in_docker("http://demo:8000/", tmp_path / "a2", "def repro(p, u): pass", run_cmd=_oserror)
    assert proof_err.outcome == ReproOutcome.ENV_ERROR
    assert proof_err.exit_code == 3


def test_run_in_docker_treats_exit_1_without_result_sentinel_as_env_error(tmp_path: Path) -> None:
    """Unhandled Python crash exiting 1 without result.json must map to env_error, never assertion_failed."""
    def _crash_exit_1(cmd: list[str], **kwargs: Any) -> Any:
        return SimpleNamespace(returncode=1, stdout="", stderr="ModuleNotFoundError: No module named 'playwright'")

    proof = run_in_docker("http://demo:8000/", tmp_path / "crash", "def repro(p, u): pass", run_cmd=_crash_exit_1)
    assert proof.outcome == ReproOutcome.ENV_ERROR
    assert proof.exit_code == 1
    assert "ModuleNotFoundError" in (proof.error or "")


def test_container_entry_classifies_exceptions_and_syntax_errors(tmp_path: Path) -> None:
    """container_entry separates assertions (1), script/syntax errors (2), and env errors (3)."""
    assert _classify_exception(AssertionError("expected visible")) == EXIT_ASSERTION_FAILED
    assert _classify_exception(PlaywrightError("net::ERR_CONNECTION_REFUSED")) == EXIT_ENV_ERROR
    assert _classify_exception(PlaywrightError("Locator timeout on #missing")) == EXIT_SCRIPT_ERROR
    assert _classify_exception(ValueError("bad selector")) == EXIT_SCRIPT_ERROR

    bad_script = tmp_path / "repro.py"
    bad_script.write_text("def broken(:\n", encoding="utf-8")
    artifacts = tmp_path / "artifacts"
    code = run_container_repro("http://demo:8000/", bad_script, artifacts)
    assert code == EXIT_SCRIPT_ERROR
    assert (artifacts / "error.txt").is_file()
    assert "SyntaxError" in (artifacts / "error.txt").read_text(encoding="utf-8")
