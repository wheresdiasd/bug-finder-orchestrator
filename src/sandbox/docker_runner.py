"""Host-side Docker launcher for isolated per-run Playwright reproduction."""

from __future__ import annotations

import json
import os
import subprocess
import time
import uuid
from pathlib import Path
from typing import Any, Callable

from langsmith import traceable

from pydantic import ValidationError

from src.orchestrator.stage2_schemas import PageEvidence, ReproOutcome, ReproProof

DEFAULT_SANDBOX_IMAGE = "bug-finder-playwright-sandbox:latest"
DEFAULT_IDLE_TIMEOUT_SECONDS = 30
DEFAULT_MAX_TIMEOUT_SECONDS = 300
POLL_INTERVAL_SECONDS = 0.5
MAX_LOG_ITEMS = 15

EXIT_CODE_TO_OUTCOME: dict[int, ReproOutcome] = {
    0: ReproOutcome.PASSED,
    1: ReproOutcome.ASSERTION_FAILED,
    2: ReproOutcome.SCRIPT_ERROR,
    3: ReproOutcome.ENV_ERROR,
    4: ReproOutcome.BOUNDARY_BLOCKED,
}


def _default_docker_user() -> str:
    return f"{os.getuid()}:{os.getgid()}" if hasattr(os, "getuid") else "pwuser"


def build_docker_command(
    target_url: str,
    attempt_dir: Path,
    *,
    image: str = DEFAULT_SANDBOX_IMAGE,
    docker_network: str | None = None,
    user: str | None = None,
    container_name: str | None = None,
) -> list[str]:
    """Build hardened docker run flags with no host secrets and no --network=host."""
    if docker_network == "host":
        raise ValueError("Using --network=host on Playwright containers is forbidden.")

    resolved_user = user or _default_docker_user()
    if resolved_user in ("0", "0:0", "root"):
        raise ValueError("Running Playwright containers as root is forbidden.")

    cmd = ["docker", "run", "--rm"]
    if container_name:
        cmd.extend(["--name", container_name])
    cmd.extend([
        "--read-only",
        "--tmpfs", "/tmp:rw,noexec,nosuid,size=512m",
        "--cap-drop=ALL",
        "--user", resolved_user,
        "--memory=2g",
        "--cpus=1",
        "-e", "HOME=/tmp",
        "-e", "XDG_CONFIG_HOME=/tmp",
        "-e", "XDG_CACHE_HOME=/tmp",
        "-v", f"{attempt_dir.resolve()}:/work:rw",
    ])
    if docker_network:
        cmd.extend(["--network", docker_network])
    cmd.extend([image, target_url, "/work/repro.py", "/work/artifacts"])
    return cmd


def _read_json_list(path: Path) -> list[dict[str, Any]]:
    if not path.is_file():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []
    return data[:MAX_LOG_ITEMS] if isinstance(data, list) else []


def _read_result_metadata(artifacts_dir: Path) -> tuple[int | None, int | None, str | None]:
    """Read (exit_code, failing_line, failing_statement) from result.json safely."""
    result_file = artifacts_dir / "result.json"
    if not result_file.is_file():
        return None, None, None
    try:
        data = json.loads(result_file.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None, None, None
    if not isinstance(data, dict):
        return None, None, None

    exit_code: int | None = None
    if "exit_code" in data and not isinstance(data["exit_code"], bool):
        try:
            exit_code = int(data["exit_code"])
        except (TypeError, ValueError):
            exit_code = None

    failing_line: int | None = None
    raw_line = data.get("failing_line")
    if raw_line is not None and not isinstance(raw_line, bool):
        try:
            failing_line = int(raw_line)
        except (TypeError, ValueError):
            failing_line = None

    raw_stmt = data.get("failing_statement")
    failing_statement = raw_stmt.strip() or None if isinstance(raw_stmt, str) else None
    return exit_code, failing_line, failing_statement


def _read_sentinel_exit_code(artifacts_dir: Path) -> int | None:
    return _read_result_metadata(artifacts_dir)[0]


def _read_page_evidence(artifacts_dir: Path) -> PageEvidence | None:
    """Validate and return page_evidence.json if present and well-formed, else None."""
    evidence_file = artifacts_dir / "page_evidence.json"
    if not evidence_file.is_file():
        return None
    try:
        data = json.loads(evidence_file.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(data, dict):
        return None
    try:
        return PageEvidence.model_validate(data)
    except ValidationError:
        return None


def _read_error_text(artifacts_dir: Path, fallback: str | None) -> str | None:
    err_file = artifacts_dir / "error.txt"
    if err_file.is_file():
        text = err_file.read_text(encoding="utf-8", errors="replace").strip()
        if text:
            return text
    return fallback.strip() if fallback and fallback.strip() else None


def _kill_timed_out_process(proc: subprocess.Popen[str], container_name: str) -> None:
    proc.terminate()
    subprocess.run(["docker", "rm", "-f", container_name], capture_output=True, check=False)
    try:
        proc.communicate(timeout=5)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.communicate()


def _run_with_heartbeat(
    cmd: list[str],
    artifacts_dir: Path,
    container_name: str,
    idle_timeout: float,
    max_timeout: float,
    poll_interval: float,
) -> tuple[int, str, str, str | None]:
    """Run subprocess while resetting inactivity timer on .heartbeat file updates."""
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    start = time.monotonic()
    last_activity = start
    last_hb_mtime = 0.0
    hb_path = artifacts_dir / ".heartbeat"

    while proc.poll() is None:
        try:
            mtime = hb_path.stat().st_mtime
            if mtime > last_hb_mtime:
                last_hb_mtime = mtime
                last_activity = time.monotonic()
        except OSError:
            pass

        now = time.monotonic()
        if now - last_activity > idle_timeout:
            _kill_timed_out_process(proc, container_name)
            return 3, "", "", f"Playwright container hung (no browser activity for {idle_timeout}s)."
        if now - start > max_timeout:
            _kill_timed_out_process(proc, container_name)
            return 3, "", "", f"Playwright container exceeded hard safety cap ({max_timeout}s)."
        time.sleep(poll_interval)

    stdout, stderr = proc.communicate()
    return int(proc.returncode), stdout or "", stderr or "", None


@traceable(name="docker_playwright_sandbox", run_type="tool")
def run_in_docker(
    target_url: str,
    attempt_dir: str | Path,
    repro_code: str,
    *,
    image: str | None = None,
    idle_timeout_seconds: float = DEFAULT_IDLE_TIMEOUT_SECONDS,
    max_timeout_seconds: float = DEFAULT_MAX_TIMEOUT_SECONDS,
    poll_interval_seconds: float = POLL_INTERVAL_SECONDS,
    docker_network: str | None = None,
    run_cmd: Callable[..., Any] | None = None,
) -> ReproProof:
    """Write repro.py into attempt_dir, execute inside Docker, and return ReproProof."""
    base = Path(attempt_dir).resolve()
    artifacts = base / "artifacts"
    artifacts.mkdir(parents=True, exist_ok=True)
    script_path = base / "repro.py"
    script_path.write_text(repro_code, encoding="utf-8")

    resolved_image = image or os.getenv("PLAYWRIGHT_SANDBOX_IMAGE") or DEFAULT_SANDBOX_IMAGE
    resolved_network = docker_network or os.getenv("PLAYWRIGHT_DOCKER_NETWORK") or None
    container_name = f"bf-sandbox-{uuid.uuid4().hex[:8]}"
    cmd = build_docker_command(
        target_url,
        base,
        image=resolved_image,
        docker_network=resolved_network,
        container_name=container_name,
    )

    failing_line: int | None = None
    failing_statement: str | None = None
    try:
        if run_cmd is not None:
            proc = run_cmd(cmd, capture_output=True, text=True, timeout=max_timeout_seconds, check=False)
            exit_code = int(proc.returncode)
            stdout, stderr, timeout_error = proc.stdout or "", proc.stderr or "", None
        else:
            exit_code, stdout, stderr, timeout_error = _run_with_heartbeat(
                cmd,
                artifacts,
                container_name,
                idle_timeout_seconds,
                max_timeout_seconds,
                poll_interval_seconds,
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
        stderr_fallback = f"Playwright container timed out after {max_timeout_seconds}s."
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
        failure_screenshot_path=str(failure_png) if failure_png.is_file() else None,
        trace_path=str(trace_zip) if trace_zip.is_file() else None,
        console_errors=_read_json_list(artifacts / "console.json"),
        network_errors=_read_json_list(artifacts / "network_errors.json"),
        page_evidence=_read_page_evidence(artifacts),
        failing_line=failing_line,
        failing_statement=failing_statement,
    )
