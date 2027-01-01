"""Two copies of the bug finder on one real Docker server must only ever delete their own browser tests.

Each copy here is the real runner in its own container. It starts and labels the browser tests itself; only the
website and the browser are small stand-ins. Set BF_TEST_RUNNER_IMAGE to check an already built runner image.
"""

from __future__ import annotations

import json
import os
import socket
import subprocess
import time
import uuid
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
DOCKER_SOCKET = Path("/var/run/docker.sock")

# "endless" is a browser test that shows activity but never finishes. "endless-fast" is the same with a `timeout`
# program that makes a minute last one second, so a limit of several minutes can be watched running out.
STAND_INS = r"""
FROM python:3.12-slim AS endless
WORKDIR /app
RUN mkdir -p /app/src/sandbox && touch /app/src/sandbox/__init__.py
COPY <<'PY' /app/src/sandbox/container_entry.py
import sys, time
from pathlib import Path
while True:
    Path(sys.argv[3], ".heartbeat").touch()
    time.sleep(1)
PY
ENTRYPOINT ["python3", "-m", "src.sandbox.container_entry"]

FROM endless AS endless-fast
COPY --chmod=755 <<'SH' /usr/local/bin/timeout
#!/bin/sh
limit=
for arg; do
  shift
  case "$limit$arg" in *[!0-9]*) ;; *) limit=found; arg=$((arg / 60)) ;; esac
  set -- "$@" "$arg"
done
exec /usr/bin/timeout "$@"
SH
"""


def _docker(*args: str, stdin: str | None = None) -> str:
    done = subprocess.run(["docker", *args], input=stdin, capture_output=True, text=True, timeout=180)
    assert done.returncode == 0, f"docker {args[0]} failed: {done.stderr}"
    return done.stdout.strip()


def _wait(what: str, ready: Callable[[], object], seconds: float = 20) -> None:
    deadline = time.monotonic() + seconds
    while not ready():
        assert time.monotonic() < deadline, f"{what}: still not true after {seconds}s"
        time.sleep(0.1)


def _exists(container: str) -> bool:
    return bool(_docker("ps", "-aq", "--filter", f"id={container}"))


def _is_running(container: str) -> bool:
    return bool(_docker("ps", "-q", "--filter", f"id={container}", "--filter", "status=running"))


class Copy:
    """One running copy of the bug finder: a real runner and one stand-in website."""

    def __init__(self, name: str, folder: Path, runner_image: str, browser_image: str) -> None:
        self.runner, self.website = f"{name}-runner", f"{name}-website"
        self.folder, self.runs, self.socket = folder, folder / "runs", folder / "r.sock"
        self.runner_image, self.browser_image = runner_image, browser_image
        self.callers: list[socket.socket] = []

    def start(self) -> None:
        self.runs.mkdir(parents=True)
        _docker(
            "run", "-d", "--init", "--name", f"{self.website}-1", "--network", "none",
            "--health-cmd", "true", "--health-interval", "200ms", "--entrypoint", "sleep", self.browser_image, "600",
        )  # fmt: skip
        settings = {
            "BF_RUNNER_SOCKET": self.socket, "BF_RUNS_DIR": self.runs, "BF_TARGET_URL": "http://127.0.0.1:5173/",
            "BF_SANDBOX_IMAGE": self.browser_image, "BF_WEBSITE": self.website, "BF_COPIES": 1,
        }  # fmt: skip
        _docker(
            "run", "-d", "--name", self.runner, "--network", "none", "--user", f"{os.getuid()}:{os.getgid()}",
            "--group-add", str(DOCKER_SOCKET.stat().st_gid), "-v", f"{DOCKER_SOCKET}:{DOCKER_SOCKET}",
            "-v", f"{self.folder}:{self.folder}", *(f"-e{key}={value}" for key, value in settings.items()),
            self.runner_image,
        )  # fmt: skip
        self.wait_until_serving()

    def _connect(self) -> socket.socket | None:
        conn = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            conn.connect(str(self.socket))
        except OSError:
            conn.close()
            return None
        self.callers.append(conn)
        return conn

    def wait_until_serving(self) -> None:
        _wait(f"{self.runner} accepts requests", self._connect)

    def start_browser_test(self) -> str:
        """Ask the runner for a test, as the bug finder does, and return the container it started."""
        run_id = uuid.uuid4().hex[:12]
        conn = self._connect()
        assert conn is not None
        # The connection stays open: the runner ends a test whose caller has left.
        check = {"route": "/", "phone_screen": False, "steps": [{"action": "see", "name": "#ok", "value": ""}]}
        conn.sendall(json.dumps({"action": "run", "run_id": run_id, "attempt": 1, "check": check}).encode() + b"\n")
        find = ("ps", "-q", "--filter", f"volume={self.runs / run_id / 'attempt_1'}", "--filter", "status=running")
        _wait("the browser test runs", lambda: _docker(*find))
        return _docker(*find)

    def crash(self) -> None:
        _docker("kill", self.runner)

    def come_back(self) -> None:
        _docker("start", self.runner)
        self.wait_until_serving()

    def stop(self) -> None:
        _docker("stop", self.runner)

    def remove(self) -> None:
        """Delete everything this copy made, whatever state the test left it in."""
        for conn in self.callers:
            conn.close()
        subprocess.run(["docker", "rm", "-f", self.runner], capture_output=True)
        attempts = [arg for path in self.runs.glob("*/attempt_*") for arg in ("--filter", f"volume={path}")]
        tests = _docker("ps", "-aq", *attempts).split() if attempts else []
        subprocess.run(["docker", "rm", "-f", f"{self.website}-1", *tests], capture_output=True)


@pytest.fixture(scope="module")
def images() -> Iterator[dict[str, str]]:
    """Build this checkout's runner and the two stand-in browser images."""
    # GitHub's machines have Docker, so there a missing Docker is a failure and never a silent skip.
    if not os.getenv("CI") and subprocess.run(["docker", "info"], capture_output=True).returncode:
        pytest.skip("Docker is not available here.")
    prefix = f"bf-cleanup-{uuid.uuid4().hex[:8]}"
    built = {target: f"{prefix}:{target}" for target in ("endless", "endless-fast")}
    try:
        for target, tag in built.items():
            _docker("build", "-q", "--target", target, "-t", tag, "-", stdin=STAND_INS)
        ready_made = os.getenv("BF_TEST_RUNNER_IMAGE")
        if not ready_made:
            built["runner"] = f"{prefix}:runner"
            _docker("build", "-q", "-t", built["runner"], "-f", str(REPO / "docker/runner/Dockerfile"), str(REPO))
        yield {"runner": ready_made or "", **built}
    finally:
        subprocess.run(["docker", "rmi", *built.values()], capture_output=True)


@pytest.fixture
def start_copy(images: dict[str, str], tmp_path: Path) -> Iterator[Callable[..., Copy]]:
    prefix = f"bf-cleanup-{uuid.uuid4().hex[:8]}"
    copies: list[Copy] = []

    def _start(name: str, browser: str = "endless") -> Copy:
        copy = Copy(f"{prefix}-{name}", tmp_path / name, images["runner"], images[browser])
        copies.append(copy)  # Listed before it starts, so a copy that fails halfway is still removed.
        copy.start()
        return copy

    yield _start
    for copy in copies:
        copy.remove()


def test_a_starting_copy_leaves_another_copys_test_running(start_copy: Callable[..., Copy]) -> None:
    a_test = start_copy("a").start_browser_test()
    start_copy("b")
    assert _is_running(a_test), "copy B deleted copy A's running test when it started"


def test_a_stopping_copy_deletes_only_its_own_test(start_copy: Callable[..., Copy]) -> None:
    a, b = start_copy("a"), start_copy("b")
    a_test, b_test = a.start_browser_test(), b.start_browser_test()
    b.stop()
    assert not _exists(b_test), "copy B left its own test behind when it stopped"
    assert _is_running(a_test), "copy B deleted copy A's running test when it stopped"


def test_a_copy_that_comes_back_after_a_crash_deletes_its_old_test(start_copy: Callable[..., Copy]) -> None:
    a = start_copy("a")
    old_test = a.start_browser_test()
    a.crash()
    assert _is_running(old_test), "the crash itself ended the test, so this proves nothing about the cleanup"
    a.come_back()
    assert not _exists(old_test), "copy A left its old test behind when it came back"


def test_a_test_ends_itself_when_its_copy_never_comes_back(start_copy: Callable[..., Copy]) -> None:
    a = start_copy("a", browser="endless-fast")
    orphan = a.start_browser_test()
    a.crash()
    assert _is_running(orphan), "the crash itself ended the test, so this proves nothing about the time limit"
    # At one second per minute, this accepts any limit up to about ten minutes.
    _wait("the test ended itself", lambda: not _exists(orphan), seconds=10)
