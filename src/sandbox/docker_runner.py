"""Host-side Docker launcher for isolated per-run Playwright reproduction."""

from __future__ import annotations

import json
import logging
import os
import subprocess
import uuid
from pathlib import Path
from typing import Protocol

from pydantic import JsonValue, ValidationError

from src.sandbox.launch import (
    DEFAULT_IDLE_TIMEOUT_SECONDS,
    DEFAULT_MAX_TIMEOUT_SECONDS,
    DEFAULT_SANDBOX_IMAGE,
    POLL_INTERVAL_SECONDS,
    _run_with_heartbeat,
    build_docker_command,
)
from src.sandbox.results import JsonObject, PageEvidence, ReproOutcome, ReproProof
from src.sandbox.runner_client import RunnerError, request, runner_socket
from src.sandbox.safe_results import is_result_file, read_result_text
from src.sandbox.script_validator import ValidatedScript

MAX_LOG_ITEMS = 15
MAX_ERROR_CHARS = 20_000
MAX_FIELD_CHARS = 2000
MAX_FIELD_ITEMS = 100

_logger = logging.getLogger(__name__)

EXIT_CODE_TO_OUTCOME: dict[int, ReproOutcome] = {
    0: ReproOutcome.PASSED,
    1: ReproOutcome.ASSERTION_FAILED,
    2: ReproOutcome.SCRIPT_ERROR,
    3: ReproOutcome.ENV_ERROR,
    4: ReproOutcome.BOUNDARY_BLOCKED,
}


class RunCommand(Protocol):
    """A stand-in for subprocess.run, so a test can replace Docker."""

    def __call__(
        self, cmd: list[str], *, capture_output: bool, text: bool, timeout: float, check: bool
    ) -> subprocess.CompletedProcess[str]: ...


def _clean_text(text: str) -> str:
    limit = 8000 if len(text) > MAX_FIELD_CHARS and "\n" in text else MAX_FIELD_CHARS
    return text[:limit].encode("utf-8", errors="replace").decode("utf-8")


def _clean(value: JsonValue) -> JsonValue:
    """Trim untrusted JSON and drop characters that can't be stored, so it can't crash or flood a run."""
    if isinstance(value, str):
        return _clean_text(value)
    if isinstance(value, list):
        return [_clean(item) for item in value[:MAX_FIELD_ITEMS]]
    if isinstance(value, dict):
        return {_clean_text(key): _clean(item) for key, item in list(value.items())[:MAX_FIELD_ITEMS]}
    return value


def _load_json(artifacts_dir: Path, name: str) -> JsonValue:
    """Return what an evidence file holds, or None when it is missing, too large or not JSON.

    Every evidence file enters here. json.loads returns Any, and JSON text can only hold a JsonValue,
    so this is the one place that gives that value its type. Callers must check its shape.
    """
    text = read_result_text(artifacts_dir, name)
    if text is None:
        return None
    try:
        loaded: JsonValue = json.loads(text, parse_constant=lambda _: None)
        return _clean(loaded)
    except (ValueError, RecursionError):
        return None


def _read_json_list(artifacts_dir: Path, name: str) -> list[JsonObject]:
    data = _load_json(artifacts_dir, name)
    return [item for item in data if isinstance(item, dict)][:MAX_LOG_ITEMS] if isinstance(data, list) else []


def _small_int(value: JsonValue) -> int | None:
    return value if type(value) is int and abs(value) < 1_000_000 else None


def _read_result_metadata(artifacts_dir: Path) -> tuple[int | None, int | None, str | None]:
    """Read (exit_code, failing_line, failing_statement) from result.json safely."""
    data = _load_json(artifacts_dir, "result.json")
    if not isinstance(data, dict):
        return None, None, None

    raw_stmt = data.get("failing_statement")
    failing_statement = raw_stmt.strip() or None if isinstance(raw_stmt, str) else None
    return _small_int(data.get("exit_code")), _small_int(data.get("failing_line")), failing_statement


def _read_page_evidence(artifacts_dir: Path) -> PageEvidence | None:
    """Validate and return page_evidence.json if present and well-formed, else None."""
    data = _load_json(artifacts_dir, "page_evidence.json")
    if not isinstance(data, dict):
        return None
    try:
        return PageEvidence.model_validate(data)
    except ValidationError:
        return None


def _read_error_text(artifacts_dir: Path, fallback: str | None) -> str | None:
    text = (read_result_text(artifacts_dir, "error.txt", truncate=True) or "").strip()
    if text:
        return text[:MAX_ERROR_CHARS]
    return fallback.strip() if fallback and fallback.strip() else None


def run_in_docker(
    target_url: str,
    attempt_dir: str | Path,
    repro_code: ValidatedScript,
    *,
    run_cmd: RunCommand | None = None,
) -> ReproProof:
    """Write repro.py into attempt_dir, execute inside Docker, and return ReproProof."""
    if not isinstance(repro_code, ValidatedScript):
        raise TypeError("The sandbox only runs a ValidatedScript.")
    base = Path(attempt_dir).resolve()
    artifacts = base / "artifacts"
    script_path = base / "repro.py"
    via_runner = run_cmd is None and runner_socket() is not None
    container_name = f"bf-sandbox-{uuid.uuid4().hex[:8]}"
    cmd: list[str] = []
    if via_runner:
        fixed_url = os.getenv("BF_TARGET_URL")
        if fixed_url != target_url:
            raise ValueError(f"The runner only tests {fixed_url}, not {target_url}.")
    else:
        artifacts.mkdir(parents=True, exist_ok=True)
        script_path.write_text(repro_code, encoding="utf-8")
        cmd = build_docker_command(
            target_url,
            base,
            image=os.getenv("PLAYWRIGHT_SANDBOX_IMAGE") or DEFAULT_SANDBOX_IMAGE,
            docker_network=os.getenv("PLAYWRIGHT_DOCKER_NETWORK") or None,
            container_name=container_name,
        )

    failing_line: int | None = None
    failing_statement: str | None = None
    try:
        if via_runner:
            reply = request("run", base, repro_code)
            exit_code = int(reply["exit_code"])
            stdout, stderr, timeout_error = reply["stdout"], reply["stderr"], reply["timeout_error"]
        elif run_cmd is not None:
            proc = run_cmd(cmd, capture_output=True, text=True, timeout=DEFAULT_MAX_TIMEOUT_SECONDS, check=False)
            exit_code = int(proc.returncode)
            stdout, stderr, timeout_error = proc.stdout or "", proc.stderr or "", None
        else:
            exit_code, stdout, stderr, timeout_error = _run_with_heartbeat(
                cmd,
                artifacts,
                container_name,
                DEFAULT_IDLE_TIMEOUT_SECONDS,
                DEFAULT_MAX_TIMEOUT_SECONDS,
                POLL_INTERVAL_SECONDS,
            )

        if timeout_error is not None:
            outcome = ReproOutcome.ENV_ERROR
            stderr_fallback = timeout_error
        else:
            sentinel, failing_line, failing_statement = _read_result_metadata(artifacts)
            if sentinel == exit_code and exit_code in EXIT_CODE_TO_OUTCOME:
                outcome = EXIT_CODE_TO_OUTCOME[exit_code]
            else:
                outcome = ReproOutcome.ENV_ERROR
            stderr_fallback = (stderr or stdout) if outcome != ReproOutcome.PASSED else None
    except subprocess.TimeoutExpired:
        exit_code = 3
        outcome = ReproOutcome.ENV_ERROR
        stderr_fallback = f"Playwright container timed out after {DEFAULT_MAX_TIMEOUT_SECONDS}s."
    except RunnerError as exc:
        exit_code = 3
        outcome = ReproOutcome.ENV_ERROR
        stderr_fallback = str(exc)
    except OSError as exc:
        exit_code = 3
        outcome = ReproOutcome.ENV_ERROR
        stderr_fallback = f"Failed to start Docker container: {exc}"

    failure_png = artifacts / "failure.png"
    trace_zip = artifacts / "trace.zip"
    return ReproProof(
        outcome=outcome,
        exit_code=exit_code,
        error=_read_error_text(artifacts, stderr_fallback),
        repro_script_path=str(script_path),
        artifacts_dir=str(artifacts),
        failure_screenshot_path=str(failure_png) if is_result_file(artifacts, "failure.png") else None,
        trace_path=str(trace_zip) if is_result_file(artifacts, "trace.zip") else None,
        console_errors=_read_json_list(artifacts, "console.json"),
        network_errors=_read_json_list(artifacts, "network_errors.json"),
        page_evidence=_read_page_evidence(artifacts),
        failing_line=failing_line,
        failing_statement=failing_statement,
    )
