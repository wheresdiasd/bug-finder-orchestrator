"""Unit tests for Docker sandbox command hardening, exit codes, and container_entry."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from playwright.sync_api import Error as PlaywrightError

from src.sandbox.check_spec import CheckSpec, CheckStep, InvalidCheckSpecError, StepAction, parse_check_spec
from src.sandbox.container_entry import (
    EXIT_ASSERTION_FAILED,
    EXIT_ENV_ERROR,
    EXIT_SCRIPT_ERROR,
    _classify_exception,
    run_container_repro,
)
from src.sandbox.docker_runner import _run_with_heartbeat, build_docker_command, run_in_docker
from src.sandbox.results import AttemptOutcome

CHECK = CheckSpec(route="/", phone_screen=False, steps=(CheckStep(action=StepAction.SEE, name="#total"),))


def test_build_docker_command_enforces_lockdown_and_forbids_host_network(tmp_path: Path) -> None:
    """Docker command enforces read-only, cap-drop, host UID:GID user, resource caps, and no host network."""
    # conftest.py stands in for a normal user when root runs the tests.
    expected_user = f"{os.getuid()}:{os.getgid()}" if os.getuid() != 0 else "1000:1000"
    cmd = build_docker_command("http://app:8000/", tmp_path, docker_network="run-net-1", container_name="bf-test-1")
    assert cmd[:3] == ["docker", "run", "--rm"]
    assert "--name" in cmd and cmd[cmd.index("--name") + 1] == "bf-test-1"
    assert "--read-only" in cmd
    assert "--cap-drop=ALL" in cmd
    assert "--user" in cmd and cmd[cmd.index("--user") + 1] == expected_user
    assert "--memory=2g" in cmd
    assert "--cpus=1" in cmd
    assert any(arg.startswith("/tmp:") for arg in cmd)
    assert "--network" in cmd and cmd[cmd.index("--network") + 1] == "run-net-1"
    assert "--network=host" not in cmd
    assert not any(".env" in arg or "OPENAI_API_KEY" in arg for arg in cmd)
    assert not any("BF_TURNSTILE_STAND_IN" in arg for arg in cmd)

    with pytest.raises(ValueError, match="--network=host"):
        build_docker_command("http://app:8000/", tmp_path, docker_network="host")
    for bad_user in ("root", "0", "0:0"):
        with pytest.raises(ValueError, match="root"):
            build_docker_command("http://app:8000/", tmp_path, user=bad_user)


@pytest.mark.parametrize(
    ("exit_code", "expected_outcome"),
    [
        (0, AttemptOutcome.PASSED),
        (1, AttemptOutcome.ASSERTION_FAILED),
        (2, AttemptOutcome.SCRIPT_ERROR),
        (3, AttemptOutcome.ENV_ERROR),
        (4, AttemptOutcome.SETUP_BLOCKED),
        (125, AttemptOutcome.ENV_ERROR),
        (137, AttemptOutcome.ENV_ERROR),
    ],
)
def test_run_in_docker_maps_exit_codes_and_reads_artifacts(
    tmp_path: Path, exit_code: int, expected_outcome: AttemptOutcome
) -> None:
    """Exit codes 0/1/2/3/4 map strictly to AttemptOutcome and unexpected codes map to env_error."""
    attempt_dir = tmp_path / "attempt_1"

    def _fake_run(cmd: list[str], **kwargs: Any) -> Any:
        artifacts = attempt_dir / "artifacts"
        (artifacts / "console.json").write_text('[{"type": "error", "text": "boom"}]', encoding="utf-8")
        (artifacts / "network_errors.json").write_text('[{"status": 500, "url": "/api"}]', encoding="utf-8")
        if exit_code in (0, 1, 2, 3, 4):
            (artifacts / "result.json").write_text(f'{{"exit_code": {exit_code}}}', encoding="utf-8")
        if exit_code in (1, 2):
            (artifacts / "failure.png").write_bytes(b"\x89PNG\r\n\x1a\n")
            (artifacts / "error.txt").write_text("AssertionError: expected $80.00", encoding="utf-8")
        (artifacts / "trace.zip").write_bytes(b"PK\x03\x04")
        return SimpleNamespace(returncode=exit_code, stdout="", stderr="stderr detail")

    record = run_in_docker("http://demo:8000/", attempt_dir, CHECK, run_cmd=_fake_run)

    assert record.outcome == expected_outcome
    assert record.exit_code == exit_code
    assert Path(record.repro_script_path).is_file()
    assert Path(record.repro_script_path).name == "check.json"
    assert len(record.console_errors) == 1
    assert len(record.network_errors) == 1
    assert record.trace_path == str(attempt_dir / "artifacts" / "trace.zip")
    assert record.failing_step is None
    assert record.failing_statement is None
    assert record.page_evidence is None
    if exit_code in (1, 2):
        assert record.failure_screenshot_path == str(attempt_dir / "artifacts" / "failure.png")
    else:
        assert record.failure_screenshot_path is None


def test_run_in_docker_reads_result_metadata_and_page_evidence(tmp_path: Path) -> None:
    """run_in_docker parses failing_step, failing_statement, and page_evidence.json safely."""
    attempt_dir = tmp_path / "attempt_meta"

    def _fake_run(cmd: list[str], **kwargs: Any) -> Any:
        artifacts = attempt_dir / "artifacts"
        (artifacts / "result.json").write_text(
            '{"exit_code": 1, "failing_step": 2, "failing_statement": "see #btn"}',
            encoding="utf-8",
        )
        (artifacts / "page_evidence.json").write_text(
            '{"page_url": "http://demo:8000/", "interactive_controls": [{"tag": "button", "disabled": true}], '
            '"status_and_alerts": [{"role": "alert", "text": "Service unavailable"}]}',
            encoding="utf-8",
        )
        return SimpleNamespace(returncode=1, stdout="", stderr="AssertionError")

    record = run_in_docker("http://demo:8000/", attempt_dir, CHECK, run_cmd=_fake_run)
    assert record.outcome == AttemptOutcome.ASSERTION_FAILED
    assert record.failing_step == 2
    assert record.failing_statement == "see #btn"
    assert record.page_evidence is not None
    assert record.page_evidence.page_url == "http://demo:8000/"
    assert record.page_evidence.interactive_controls[0]["disabled"] is True
    assert record.page_evidence.status_and_alerts[0]["text"] == "Service unavailable"

    corrupt_dir = tmp_path / "attempt_corrupt"

    def _fake_corrupt(cmd: list[str], **kwargs: Any) -> Any:
        artifacts = corrupt_dir / "artifacts"
        (artifacts / "result.json").write_text('{"exit_code": 2}', encoding="utf-8")
        (artifacts / "page_evidence.json").write_text("{not valid json", encoding="utf-8")
        return SimpleNamespace(returncode=2, stdout="", stderr="Error")

    corrupt_record = run_in_docker("http://demo:8000/", corrupt_dir, CHECK, run_cmd=_fake_corrupt)
    assert corrupt_record.outcome == AttemptOutcome.SCRIPT_ERROR
    assert corrupt_record.page_evidence is None


def test_run_in_docker_maps_timeout_and_oserror_to_env_error(tmp_path: Path) -> None:
    """Container timeout and missing docker binary always map to env_error (never assertion_failed)."""
    def _timeout(cmd: list[str], **kwargs: Any) -> Any:
        raise subprocess.TimeoutExpired(cmd=cmd, timeout=60)

    timeout_record = run_in_docker("http://demo:8000/", tmp_path / "a1", CHECK, run_cmd=_timeout)
    assert timeout_record.outcome == AttemptOutcome.ENV_ERROR
    assert timeout_record.exit_code == 3
    assert "timed out" in (timeout_record.error or "").lower()

    def _oserror(cmd: list[str], **kwargs: Any) -> Any:
        raise FileNotFoundError("docker not found")

    oserror_record = run_in_docker("http://demo:8000/", tmp_path / "a2", CHECK, run_cmd=_oserror)
    assert oserror_record.outcome == AttemptOutcome.ENV_ERROR
    assert oserror_record.exit_code == 3


def test_run_in_docker_treats_exit_1_without_result_sentinel_as_env_error(tmp_path: Path) -> None:
    """Unhandled Python crash exiting 1 without result.json must map to env_error, never assertion_failed."""
    def _crash_exit_1(cmd: list[str], **kwargs: Any) -> Any:
        return SimpleNamespace(returncode=1, stdout="", stderr="ModuleNotFoundError: No module named 'playwright'")

    record = run_in_docker("http://demo:8000/", tmp_path / "crash", CHECK, run_cmd=_crash_exit_1)
    assert record.outcome == AttemptOutcome.ENV_ERROR
    assert record.exit_code == 1
    assert "ModuleNotFoundError" in (record.error or "")


def test_container_entry_classifies_exceptions_and_invalid_check_json(tmp_path: Path) -> None:
    """container_entry separates assertions (1), spec/script errors (2), and env errors (3)."""
    assert _classify_exception(AssertionError("expected visible")) == EXIT_ASSERTION_FAILED
    assert (
        _classify_exception(
            AssertionError(
                "Locator expected to be visible\n"
                "Error: strict mode violation: get_by_role('button') resolved to 4 elements"
            )
        )
        == EXIT_SCRIPT_ERROR
    )
    assert _classify_exception(PlaywrightError("net::ERR_CONNECTION_REFUSED")) == EXIT_ENV_ERROR
    assert _classify_exception(PlaywrightError("Locator timeout on #missing")) == EXIT_SCRIPT_ERROR
    assert _classify_exception(ValueError("bad selector")) == EXIT_SCRIPT_ERROR

    bad_check = tmp_path / "check.json"
    bad_check.write_text("{not valid json", encoding="utf-8")
    artifacts = tmp_path / "artifacts"
    code = run_container_repro("http://demo:8000/", bad_check, artifacts)
    assert code == EXIT_SCRIPT_ERROR
    assert (artifacts / "error.txt").is_file()
    assert "InvalidCheckSpecError" in (artifacts / "error.txt").read_text(encoding="utf-8")


def test_parse_check_spec_accepts_valid_spec_and_rejects_unknown_actions() -> None:
    """CheckSpec parser accepts structured steps and rejects arbitrary actions."""
    spec = parse_check_spec({
        "route": "/checkout",
        "phone_screen": False,
        "steps": [{"action": "text", "name": "#total", "value": "$80.00"}],
    })
    assert spec.route == "/checkout"
    with pytest.raises(InvalidCheckSpecError, match="unsupported action"):
        parse_check_spec({
            "route": "/checkout",
            "phone_screen": False,
            "steps": [{"action": "evaluate", "name": "", "value": "window.location"}],
        })


def test_run_with_heartbeat_allows_active_progress_and_kills_hung_process(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Heartbeat keeps active slow runs alive past idle_timeout and kills stalled runs."""
    monkeypatch.setattr(
        "src.sandbox.docker_runner.subprocess.run",
        lambda *a, **kw: SimpleNamespace(returncode=0),
    )

    active_dir = tmp_path / "active"
    active_dir.mkdir()
    active_script = (
        "import time\n"
        "from pathlib import Path\n"
        f"hb = Path({str(active_dir / '.heartbeat')!r})\n"
        "for i in range(4):\n"
        "    hb.write_text(str(time.time()))\n"
        "    time.sleep(0.1)\n"
    )
    code, _, _, err = _run_with_heartbeat(
        [sys.executable, "-c", active_script],
        active_dir,
        "bf-active",
        idle_timeout=0.25,
        max_timeout=5.0,
        poll_interval=0.05,
    )
    assert code == 0
    assert err is None

    hung_dir = tmp_path / "hung"
    hung_dir.mkdir()
    code_h, _, _, err_h = _run_with_heartbeat(
        [sys.executable, "-c", "import time; time.sleep(5)"],
        hung_dir,
        "bf-hung",
        idle_timeout=0.25,
        max_timeout=5.0,
        poll_interval=0.05,
    )
    assert code_h == 3
    assert err_h is not None and "hung" in err_h.lower()


@pytest.mark.parametrize("stdout, stderr, expected", [("out", "err", "err"), ("out", "", "out"), ("", "", None)])
def test_run_in_docker_reports_stderr_before_stdout_when_no_error_file_exists(
    tmp_path: Path, stdout: str, stderr: str, expected: str | None
) -> None:
    """The two outputs are both plain text, so only this test tells them apart."""
    def _fake_run(cmd: list[str], **kwargs: Any) -> Any:
        return SimpleNamespace(returncode=2, stdout=stdout, stderr=stderr)

    record = run_in_docker("http://demo:8000/", tmp_path / "a", CHECK, run_cmd=_fake_run)
    assert (record.outcome, record.error) == (AttemptOutcome.ENV_ERROR, expected)
