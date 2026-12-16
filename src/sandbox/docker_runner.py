"""Host-side Docker launcher for isolated per-run Playwright reproduction."""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path
from typing import Any, Callable

from src.orchestrator.stage2_schemas import ReproOutcome, ReproProof

DEFAULT_SANDBOX_IMAGE = "bug-finder-playwright-sandbox:latest"
DEFAULT_TIMEOUT_SECONDS = 60
MAX_LOG_ITEMS = 15

EXIT_CODE_TO_OUTCOME: dict[int, ReproOutcome] = {
    0: ReproOutcome.PASSED,
    1: ReproOutcome.ASSERTION_FAILED,
    2: ReproOutcome.SCRIPT_ERROR,
    3: ReproOutcome.ENV_ERROR,
}


def build_docker_command(
    target_url: str,
    attempt_dir: Path,
    *,
    image: str = DEFAULT_SANDBOX_IMAGE,
    docker_network: str | None = None,
) -> list[str]:
    """Build hardened docker run flags with no host secrets and no --network=host."""
    if docker_network == "host":
        raise ValueError("Using --network=host on Playwright containers is forbidden.")

    cmd = [
        "docker", "run", "--rm",
        "--read-only",
        "--tmpfs", "/tmp:rw,noexec,nosuid,size=256m",
        "--cap-drop=ALL",
        "--user", "pwuser",
        "--memory=2g",
        "--cpus=1",
        "-e", "HOME=/tmp",
        "-e", "XDG_CONFIG_HOME=/tmp",
        "-e", "XDG_CACHE_HOME=/tmp",
        "-v", f"{attempt_dir.resolve()}:/work:rw",
    ]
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


def _read_sentinel_exit_code(artifacts_dir: Path) -> int | None:
    result_file = artifacts_dir / "result.json"
    if not result_file.is_file():
        return None
    try:
        data = json.loads(result_file.read_text(encoding="utf-8"))
        return int(data["exit_code"])
    except (OSError, KeyError, TypeError, ValueError, json.JSONDecodeError):
        return None


def _read_error_text(artifacts_dir: Path, fallback: str | None) -> str | None:
    err_file = artifacts_dir / "error.txt"
    if err_file.is_file():
        text = err_file.read_text(encoding="utf-8", errors="replace").strip()
        if text:
            return text
    return fallback.strip() if fallback and fallback.strip() else None


def run_in_docker(
    target_url: str,
    attempt_dir: str | Path,
    repro_code: str,
    *,
    image: str | None = None,
    timeout_seconds: int = DEFAULT_TIMEOUT_SECONDS,
    docker_network: str | None = None,
    run_cmd: Callable[..., Any] = subprocess.run,
) -> ReproProof:
    """Write repro.py into attempt_dir, execute inside Docker, and return ReproProof."""
    base = Path(attempt_dir).resolve()
    artifacts = base / "artifacts"
    artifacts.mkdir(parents=True, exist_ok=True)
    script_path = base / "repro.py"
    script_path.write_text(repro_code, encoding="utf-8")
    os.chmod(base, 0o755)
    os.chmod(script_path, 0o644)
    os.chmod(artifacts, 0o777)

    resolved_image = image or os.getenv("PLAYWRIGHT_SANDBOX_IMAGE") or DEFAULT_SANDBOX_IMAGE
    cmd = build_docker_command(target_url, base, image=resolved_image, docker_network=docker_network)

    try:
        proc = run_cmd(cmd, capture_output=True, text=True, timeout=timeout_seconds, check=False)
        exit_code = int(proc.returncode)
        sentinel = _read_sentinel_exit_code(artifacts)
        if sentinel == exit_code and exit_code in EXIT_CODE_TO_OUTCOME:
            outcome = EXIT_CODE_TO_OUTCOME[exit_code]
        else:
            outcome = ReproOutcome.ENV_ERROR
        stderr_fallback = (proc.stderr or proc.stdout or "") if outcome != ReproOutcome.PASSED else None
    except subprocess.TimeoutExpired:
        exit_code = 3
        outcome = ReproOutcome.ENV_ERROR
        stderr_fallback = f"Playwright container timed out after {timeout_seconds}s."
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
    )
