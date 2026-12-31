"""Start one locked-down browser test container. Standard library only, so the runner stays small."""

from __future__ import annotations

import os
import subprocess
import threading
import time
from pathlib import Path
from typing import IO, Callable, NamedTuple

DEFAULT_SANDBOX_IMAGE = "bug-finder-playwright-sandbox:latest"
DEFAULT_IDLE_TIMEOUT_SECONDS = 30
DEFAULT_MAX_TIMEOUT_SECONDS = 300
SELF_STOP_SECONDS = DEFAULT_MAX_TIMEOUT_SECONDS + 30
POLL_INTERVAL_SECONDS = 0.5
MAX_RESULT_FILE_BYTES = 200 * 1024 * 1024
MAX_OUTPUT_BYTES = 16 * 1024


class ContainerResult(NamedTuple):
    """What one finished browser test gives back.

    The runner sends it to the bug finder as one JSON object. The field names are the keys of that
    object, in this order, so both ends take the names from here.
    """

    exit_code: int
    stdout: str
    stderr: str
    timeout_error: str | None


class RunRequest(NamedTuple):
    """The one line the bug finder sends to the runner. The field names are its JSON keys, in this order."""

    action: str
    run_id: str
    attempt: int
    check: dict[str, object]


# The key of the runner's other reply, which gives the reason it ran nothing.
REFUSED = "refused"


def _default_docker_user() -> str:
    return f"{os.getuid()}:{os.getgid()}" if hasattr(os, "getuid") else "pwuser"


def docker_environment() -> dict[str, str]:
    """Only what the docker command needs, so it never inherits this process's keys."""
    needed = ("PATH", "HOME", "TMPDIR", "XDG_CONFIG_HOME", "XDG_RUNTIME_DIR", "SSH_AUTH_SOCK")
    return {name: value for name, value in os.environ.items() if name in needed or name.startswith("DOCKER_")}


def build_docker_command(
    target_url: str,
    attempt_dir: Path,
    *,
    image: str = DEFAULT_SANDBOX_IMAGE,
    docker_network: str | None = None,
    user: str | None = None,
    container_name: str | None = None,
    label: str | None = None,
    turnstile_stand_in: bool = False,
) -> list[str]:
    """Build hardened docker run flags with no host secrets and no --network=host."""
    if docker_network == "host":
        raise ValueError("Using --network=host on Playwright containers is forbidden.")

    resolved_user = user or _default_docker_user()
    if resolved_user.split(":", 1)[0] in ("0", "root"):
        raise ValueError("Running Playwright containers as root is forbidden.")

    cmd = ["docker", "run", "--rm", "--pull=never", "--log-driver=none"]
    if container_name:
        cmd.extend(["--name", container_name])
    if label:
        cmd.extend(["--label", label])
    cmd.extend([
        "--read-only",
        "--tmpfs", "/tmp:rw,noexec,nosuid,size=512m",
        "--cap-drop=ALL",
        "--security-opt", "no-new-privileges",
        "--user", resolved_user,
        "--memory=2g",
        "--cpus=1",
        "--pids-limit=512",
        "--ulimit", f"fsize={MAX_RESULT_FILE_BYTES}",
        "-e", "HOME=/tmp",
        "-e", "XDG_CONFIG_HOME=/tmp",
        "-e", "XDG_CACHE_HOME=/tmp",
        "-v", f"{attempt_dir.resolve()}:/work:rw",
    ])
    if turnstile_stand_in:
        cmd.extend(["-e", "BF_TURNSTILE_STAND_IN=1"])
    # Without a chosen network, Docker would give the script internet access.
    cmd.extend(["--network", docker_network or "none"])
    # If the program that started this test crashes, nothing else stops it, so it also stops itself.
    cmd.extend(["--entrypoint", "timeout", image, "-s", "KILL", str(SELF_STOP_SECONDS)])
    cmd.extend(["python3", "-m", "src.sandbox.container_entry", target_url, "/work/check.json", "/work/artifacts"])
    return cmd


def _keep_tail(stream: IO[bytes], tail: bytearray) -> None:
    """Drain a pipe so a chatty test never blocks, keeping only the last part."""
    # Popen's pipes are buffered readers, which have read1, but the library's types call them IO[bytes].
    while chunk := stream.read1(65536):  # type: ignore[attr-defined]
        tail += chunk
        del tail[:-MAX_OUTPUT_BYTES]


def _kill(proc: subprocess.Popen[bytes], container_name: str) -> None:
    proc.terminate()
    subprocess.run(["docker", "rm", "-f", container_name], capture_output=True, check=False, env=docker_environment())
    try:
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait()


def _run_with_heartbeat(
    cmd: list[str],
    artifacts_dir: Path,
    container_name: str,
    idle_timeout: float,
    max_timeout: float,
    poll_interval: float,
    should_stop: Callable[[], str | None] | None = None,
) -> ContainerResult:
    """Run subprocess while resetting inactivity timer on .heartbeat file updates.

    should_stop is checked on every poll and returns a reason to end the test early.
    """
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=docker_environment())
    tails = (bytearray(), bytearray())
    readers = [
        threading.Thread(target=_keep_tail, args=(stream, tail), daemon=True)
        for stream, tail in zip((proc.stdout, proc.stderr), tails)
    ]
    for reader in readers:
        reader.start()
    start = time.monotonic()
    last_activity = start
    last_hb_mtime = 0.0
    hb_path = artifacts_dir / ".heartbeat"

    while proc.poll() is None:
        try:
            mtime = hb_path.lstat().st_mtime
            if mtime > last_hb_mtime:
                last_hb_mtime = mtime
                last_activity = time.monotonic()
        except OSError:
            pass

        now = time.monotonic()
        reason = should_stop() if should_stop else None
        if reason is None and now - last_activity > idle_timeout:
            reason = f"Playwright container hung (no browser activity for {idle_timeout}s)."
        if reason is None and now - start > max_timeout:
            reason = f"Playwright container exceeded hard safety cap ({max_timeout}s)."
        if reason is not None:
            _kill(proc, container_name)
            return ContainerResult(exit_code=3, stdout="", stderr="", timeout_error=reason)
        time.sleep(poll_interval)

    for reader in readers:
        reader.join(timeout=5)
    stdout, stderr = (bytes(tail).decode("utf-8", errors="replace") for tail in tails)
    return ContainerResult(exit_code=int(proc.returncode), stdout=stdout, stderr=stderr, timeout_error=None)
