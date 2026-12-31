"""The runner: the only part that controls Docker. It has no keys and no network.

It accepts a run ID, an attempt number and a script. The image, folder, network, limits and website
address come from its own settings and can never be chosen by the caller.
"""

from __future__ import annotations

import json
import os
import queue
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
from types import FrameType
from typing import Callable, NewType, TypedDict

from src.sandbox.launch import (
    DEFAULT_IDLE_TIMEOUT_SECONDS,
    DEFAULT_MAX_TIMEOUT_SECONDS,
    POLL_INTERVAL_SECONDS,
    REFUSED,
    ContainerResult,
    RunRequest,
    _run_with_heartbeat,
    build_docker_command,
)

FIELDS = set(RunRequest._fields)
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
DOCKER_SECONDS = 30


# A run ID that parse_request has checked. It becomes a folder name, so no other text may stand in for it.
RunId = NewType("RunId", str)


class Settings(TypedDict):
    """Everything the runner takes from its environment. main loads each one before it serves a request."""

    BF_RUNS_DIR: str
    BF_TARGET_URL: str
    BF_SANDBOX_IMAGE: str
    BF_WEBSITE: str


class Refused(ValueError):
    """The request is not one this runner allows."""


def parse_request(raw: bytes) -> tuple[RunId, int, str]:
    """Return (run_id, attempt, script), or raise Refused."""
    if len(raw) > MAX_REQUEST_BYTES:
        raise Refused("request too large")
    try:
        data: object = json.loads(raw)
    except ValueError:
        raise Refused("not valid JSON") from None
    if not isinstance(data, dict) or set(data) != FIELDS:
        raise Refused("only action, run_id, attempt and script are accepted")
    # The caller chose these values, so each one is unknown until its own check below passes.
    sent: dict[str, object] = data
    action, run_id, attempt, script = (sent[name] for name in RunRequest._fields)
    if action != "run":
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
    return RunId(run_id), attempt, script


def prepare_attempt(runs_dir: Path, run_id: RunId, attempt: int, script: str) -> Path:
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


def free_copies(website: str, count: int) -> queue.SimpleQueue[str]:
    """Return the website copies that no test is using. Compose numbers them from 1."""
    free: queue.SimpleQueue[str] = queue.SimpleQueue()
    for number in range(1, count + 1):
        free.put(f"{website}-{number}")
    return free


def reset_website(name: str) -> None:
    """Restart one website copy so signups and rate limits from one test never affect the next."""

    def _docker(*args: str) -> str:
        done = subprocess.run(["docker", *args], capture_output=True, text=True, check=True, timeout=DOCKER_SECONDS)
        return done.stdout.strip()

    try:
        _docker("restart", "--time", "3", name)
        deadline = time.monotonic() + WEBSITE_READY_SECONDS
        while time.monotonic() < deadline:
            if _docker("inspect", "-f", "{{.State.Health.Status}}", name) == "healthy":
                return
            time.sleep(0.5)
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as exc:
        raise Refused(f"website copy {name} did not restart") from exc
    raise Refused(f"website copy {name} did not become ready")


def handle_request(
    raw: bytes, settings: Settings, free: queue.SimpleQueue[str], caller_gone: Callable[[], bool] = lambda: False
) -> dict[str, object]:
    """Validate one request, wait for a free website copy, and test it. No two tests share a copy.

    Returns the reply as the JSON object that goes to the caller: the fields of a ContainerResult.
    """
    run_id, attempt, script = parse_request(raw)
    website = free.get()
    print(f"run {run_id} attempt {attempt}: uses {website}", flush=True)
    try:
        return _run_test(run_id, attempt, script, website, settings, caller_gone)._asdict()
    finally:
        free.put(website)


def _run_test(
    run_id: RunId, attempt: int, script: str, website: str, settings: Settings, caller_gone: Callable[[], bool]
) -> ContainerResult:
    """Run one test with fixed settings and return the container result, with its output trimmed."""
    runs_dir = Path(settings["BF_RUNS_DIR"])
    if caller_gone():
        raise Refused("caller left")
    if disk_is_low(runs_dir):
        raise Refused("server disk is nearly full")
    attempt_dir = prepare_attempt(runs_dir, run_id, attempt, script)
    reset_website(website)

    def _should_stop() -> str | None:
        if folder_too_big(attempt_dir) or disk_is_low(runs_dir):
            return "Browser test wrote too much data."
        return "Caller left." if caller_gone() else None

    name = f"bf-sandbox-{uuid.uuid4().hex[:8]}"
    cmd = build_docker_command(
        settings["BF_TARGET_URL"],
        attempt_dir,
        image=settings["BF_SANDBOX_IMAGE"],
        docker_network=f"container:{website}",
        container_name=name,
        label=tests_label(settings["BF_WEBSITE"]),
        turnstile_stand_in=True,
    )
    # From here on the four values go by name. _make also takes the bare tuple that a stand-in may return.
    done = ContainerResult._make(
        _run_with_heartbeat(
            cmd,
            attempt_dir / "artifacts",
            name,
            DEFAULT_IDLE_TIMEOUT_SECONDS,
            DEFAULT_MAX_TIMEOUT_SECONDS,
            POLL_INTERVAL_SECONDS,
            _should_stop,
        )
    )
    if folder_too_big(attempt_dir):
        # Checked again after the test ends, since the last write can land between two checks.
        shutil.rmtree(attempt_dir / "artifacts", ignore_errors=True)
        done = done._replace(exit_code=3, timeout_error="Browser test wrote too much data; its results were deleted.")
    return done._replace(stdout=done.stdout[-MAX_OUTPUT_CHARS:], stderr=done.stderr[-MAX_OUTPUT_CHARS:])


def tests_label(website: str) -> str:
    """Mark a browser test as belonging to this copy of the bug finder.

    The website name stays the same after a crash, so a restarted copy still recognizes its own old
    tests. A new random name on each start would not.
    """
    return f"oneup.bug-finder={website}"


def remove_leftovers(website: str) -> None:
    """Delete this copy's browser tests left by a crash, and never another copy's.

    Accepted gap: a crash just as a test is created can leave a container that never started. It uses
    no processor or memory, and is deleted here when the same copy returns.
    """
    found = subprocess.run(
        ["docker", "ps", "-aq", "--filter", f"label={tests_label(website)}"], capture_output=True, text=True, check=True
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
    server: RunnerServer  # Only RunnerServer creates this handler.

    def handle(self) -> None:
        conn: socket.socket = self.request
        try:
            reply = handle_request(read_request(conn), self.server.settings, self.server.free, lambda: _caller_gone(conn))
        except Refused as exc:
            reply = {REFUSED: str(exc)}
        except Exception as exc:  # Keep serving, and tell the caller only the kind of failure.
            print(f"request failed: {type(exc).__name__}: {exc}", flush=True)
            reply = {REFUSED: f"internal error ({type(exc).__name__})"}
        print(f"refused: {reply[REFUSED]}" if REFUSED in reply else "done", flush=True)
        try:
            conn.settimeout(REQUEST_DEADLINE_SECONDS)
            conn.sendall(json.dumps(reply).encode() + b"\n")
        except OSError:
            pass


class RunnerServer(socketserver.ThreadingUnixStreamServer):
    """Answer each request in its own thread. The free website copies limit how many tests run."""

    daemon_threads = True  # A running test must not delay a stop; its container is removed there.

    def __init__(self, socket_path: str, settings: Settings, free: queue.SimpleQueue[str]) -> None:
        self.settings, self.free = settings, free
        super().__init__(socket_path, _Handler)


def main() -> int:
    """Serve requests on a private socket file."""
    settings = Settings(
        BF_RUNS_DIR=os.environ["BF_RUNS_DIR"],
        BF_TARGET_URL=os.environ["BF_TARGET_URL"],
        BF_SANDBOX_IMAGE=os.environ["BF_SANDBOX_IMAGE"],
        BF_WEBSITE=os.environ["BF_WEBSITE"],
    )
    free = free_copies(settings["BF_WEBSITE"], int(os.environ["BF_COPIES"]))
    socket_path = Path(os.environ["BF_RUNNER_SOCKET"])

    def _stop(signum: int, frame: FrameType | None) -> None:
        remove_leftovers(settings["BF_WEBSITE"])
        sys.exit(0)

    signal.signal(signal.SIGTERM, _stop)
    remove_leftovers(settings["BF_WEBSITE"])
    socket_path.unlink(missing_ok=True)
    with RunnerServer(str(socket_path), settings, free) as server:
        socket_path.chmod(0o600)
        print("runner ready", flush=True)
        server.serve_forever()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
