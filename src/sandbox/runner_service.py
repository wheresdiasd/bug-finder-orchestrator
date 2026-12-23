"""The runner: the only part that controls Docker. It has no keys and no network.

It accepts a run ID, an attempt number and a script. The image, folder, network, limits and website
address come from its own settings and can never be chosen by the caller.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import signal
import socket
import socketserver
import subprocess
import sys
import time
import uuid
from pathlib import Path
from typing import Any, Callable

from src.sandbox.launch import (
    DEFAULT_IDLE_TIMEOUT_SECONDS,
    DEFAULT_MAX_TIMEOUT_SECONDS,
    POLL_INTERVAL_SECONDS,
    _run_with_heartbeat,
    build_docker_command,
)

LABEL = "oneup.bug-finder=runner-sandbox"
FIELDS = {"action", "run_id", "attempt", "script"}
RUN_ID_RE = re.compile(r"[0-9a-f]{12}")
MAX_ATTEMPT = 10
MAX_SCRIPT_BYTES = 64 * 1024
MAX_REQUEST_BYTES = 512 * 1024
MAX_OUTPUT_CHARS = 8000
REQUEST_DEADLINE_SECONDS = 10
MAX_ATTEMPT_BYTES = 500 * 1024 * 1024
MAX_ATTEMPT_FILES = 2000
MIN_FREE_BYTES = 10 * 1024**3
MIN_FREE_INODES = 100_000
WEBSITE_READY_SECONDS = 60


class Refused(ValueError):
    """The request is not one this runner allows."""


def parse_request(raw: bytes) -> tuple[str, str, int, str]:
    """Return (action, run_id, attempt, script), or raise Refused."""
    if len(raw) > MAX_REQUEST_BYTES:
        raise Refused("request too large")
    try:
        data = json.loads(raw)
    except ValueError:
        raise Refused("not valid JSON") from None
    if not isinstance(data, dict) or set(data) != FIELDS:
        raise Refused("only action, run_id, attempt and script are accepted")
    action, run_id, attempt, script = data["action"], data["run_id"], data["attempt"], data["script"]
    if action not in ("run", "save"):
        raise Refused("unknown action")
    if not isinstance(run_id, str) or not RUN_ID_RE.fullmatch(run_id):
        raise Refused("bad run_id")
    if type(attempt) is not int or not 1 <= attempt <= MAX_ATTEMPT:
        raise Refused("bad attempt")
    if not isinstance(script, str):
        raise Refused("bad script")
    try:
        size = len(script.encode("utf-8"))
    except UnicodeEncodeError:
        raise Refused("bad script") from None
    if size > MAX_SCRIPT_BYTES:
        raise Refused("script too large")
    return action, run_id, attempt, script


def prepare_attempt(runs_dir: Path, run_id: str, attempt: int, script: str) -> Path:
    """Create a new attempt folder. An existing one is refused, so results are never overwritten."""
    run_dir = runs_dir / run_id
    run_dir.mkdir(exist_ok=True)
    if run_dir.is_symlink():
        raise Refused("run folder is a link")
    attempt_dir = run_dir / f"attempt_{attempt}"
    try:
        attempt_dir.mkdir()
    except FileExistsError:
        raise Refused("attempt already exists") from None
    (attempt_dir / "artifacts").mkdir()
    (attempt_dir / "repro.py").write_text(script, encoding="utf-8")
    return attempt_dir


def disk_is_low(folder: Path) -> bool:
    """Return True when the server's disk is too full to accept test results."""
    info = os.statvfs(folder)
    # Some filesystems report no inode total at all; only judge inodes where there is one.
    return info.f_bavail * info.f_frsize < MIN_FREE_BYTES or 0 < info.f_files and info.f_favail < MIN_FREE_INODES


def folder_too_big(folder: Path) -> bool:
    """Measure a test's output without following links, stopping as soon as a limit is passed."""
    total = count = 0
    pending = [folder]
    while pending:
        try:
            with os.scandir(pending.pop()) as entries:
                for entry in entries:
                    count += 1
                    if entry.is_dir(follow_symlinks=False):
                        pending.append(Path(entry.path))
                    else:
                        total += entry.stat(follow_symlinks=False).st_size
                    if count > MAX_ATTEMPT_FILES or total > MAX_ATTEMPT_BYTES:
                        return True
        except OSError:
            continue
    return False


def reset_website(network: str) -> None:
    """Restart the website so signups and rate limits from one test never affect the next."""
    name = network.removeprefix("container:")
    if name == network:
        return
    subprocess.run(["docker", "restart", "--time", "3", name], capture_output=True, check=True)
    deadline = time.monotonic() + WEBSITE_READY_SECONDS
    while time.monotonic() < deadline:
        health = subprocess.run(
            ["docker", "inspect", "-f", "{{.State.Health.Status}}", name], capture_output=True, text=True, check=True
        )
        if health.stdout.strip() == "healthy":
            return
        time.sleep(0.5)
    raise Refused("website did not start")


def handle_request(
    raw: bytes, settings: dict[str, str], caller_gone: Callable[[], bool] = lambda: False
) -> dict[str, Any]:
    """Validate one request, run it with fixed settings, and return the raw container result."""
    action, run_id, attempt, script = parse_request(raw)
    runs_dir = Path(settings["BF_RUNS_DIR"])
    if caller_gone():
        raise Refused("caller left")
    if disk_is_low(runs_dir):
        raise Refused("server disk is nearly full")
    attempt_dir = prepare_attempt(runs_dir, run_id, attempt, script)
    if action == "save":
        return {"saved": True}
    reset_website(settings["BF_SANDBOX_NETWORK"])

    def _should_stop() -> str | None:
        if folder_too_big(attempt_dir) or disk_is_low(runs_dir):
            return "Browser test wrote too much data."
        return "Caller left." if caller_gone() else None

    name = f"bf-sandbox-{uuid.uuid4().hex[:8]}"
    cmd = build_docker_command(
        settings["BF_TARGET_URL"],
        attempt_dir,
        image=settings["BF_SANDBOX_IMAGE"],
        docker_network=settings["BF_SANDBOX_NETWORK"],
        container_name=name,
        label=LABEL,
        turnstile_stand_in=True,
    )
    exit_code, stdout, stderr, timeout_error = _run_with_heartbeat(
        cmd,
        attempt_dir / "artifacts",
        name,
        DEFAULT_IDLE_TIMEOUT_SECONDS,
        DEFAULT_MAX_TIMEOUT_SECONDS,
        POLL_INTERVAL_SECONDS,
        _should_stop,
    )
    if folder_too_big(attempt_dir):
        # Checked again after the test ends, since the last write can land between two checks.
        shutil.rmtree(attempt_dir / "artifacts", ignore_errors=True)
        exit_code, timeout_error = 3, "Browser test wrote too much data; its results were deleted."
    return {
        "exit_code": exit_code,
        "stdout": stdout[-MAX_OUTPUT_CHARS:],
        "stderr": stderr[-MAX_OUTPUT_CHARS:],
        "timeout_error": timeout_error,
    }


def remove_leftovers() -> None:
    """Delete browser tests left by a crash. Only containers carrying this runner's label match."""
    found = subprocess.run(
        ["docker", "ps", "-aq", "--filter", f"label={LABEL}"], capture_output=True, text=True, check=True
    ).stdout.split()
    if found:
        subprocess.run(["docker", "rm", "-f", *found], capture_output=True, check=False)
        print(f"removed {len(found)} leftover browser test(s)", flush=True)


def read_request(conn: socket.socket) -> bytes:
    """Read one line within a single overall deadline, so a slow sender can't hold the runner."""
    deadline = time.monotonic() + REQUEST_DEADLINE_SECONDS
    data = bytearray()
    while b"\n" not in data:
        remaining = deadline - time.monotonic()
        if remaining <= 0 or len(data) > MAX_REQUEST_BYTES:
            raise Refused("request too slow or too large")
        conn.settimeout(remaining)
        try:
            chunk = conn.recv(65536)
        except TimeoutError:
            raise Refused("request too slow or too large") from None
        if not chunk:
            raise Refused("incomplete request")
        data += chunk
    return bytes(data.split(b"\n", 1)[0])


def _caller_gone(conn: socket.socket) -> bool:
    conn.setblocking(False)  # With a timeout set, Python would wait here and then report an error.
    try:
        return conn.recv(1, socket.MSG_PEEK) == b""
    except BlockingIOError:
        return False
    except OSError:
        return True


class _Handler(socketserver.BaseRequestHandler):
    def handle(self) -> None:
        conn: socket.socket = self.request
        try:
            reply = handle_request(read_request(conn), self.server.settings, lambda: _caller_gone(conn))  # type: ignore[attr-defined]
        except Refused as exc:
            reply = {"refused": str(exc)}
        except Exception as exc:  # Keep serving, and tell the caller only the kind of failure.
            print(f"request failed: {type(exc).__name__}: {exc}", flush=True)
            reply = {"refused": f"internal error ({type(exc).__name__})"}
        print("refused: " + reply["refused"] if "refused" in reply else "done", flush=True)
        try:
            conn.settimeout(REQUEST_DEADLINE_SECONDS)
            conn.sendall(json.dumps(reply).encode() + b"\n")
        except OSError:
            pass


def main() -> int:
    """Serve requests one at a time on a private socket file."""
    settings = {k: os.environ[k] for k in ("BF_RUNS_DIR", "BF_TARGET_URL", "BF_SANDBOX_IMAGE", "BF_SANDBOX_NETWORK")}
    socket_path = Path(os.environ["BF_RUNNER_SOCKET"])

    def _stop(*_: Any) -> None:
        remove_leftovers()
        sys.exit(0)

    signal.signal(signal.SIGTERM, _stop)
    remove_leftovers()
    socket_path.unlink(missing_ok=True)
    with socketserver.UnixStreamServer(str(socket_path), _Handler) as server:
        server.settings = settings  # type: ignore[attr-defined]
        socket_path.chmod(0o600)
        print("runner ready", flush=True)
        server.serve_forever()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
