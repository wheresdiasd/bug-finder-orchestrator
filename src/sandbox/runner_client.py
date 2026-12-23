"""Ask the runner to start a browser test. The bug finder has no Docker access of its own."""

from __future__ import annotations

import json
import os
import re
import socket
from pathlib import Path
from typing import Any

SOCKET_ENV = "BF_RUNNER_SOCKET"
MAX_REPLY_BYTES = 256 * 1024
_ATTEMPT_RE = re.compile(r"attempt_([1-9][0-9]?)")


class RunnerError(RuntimeError):
    """The runner refused the request or could not be reached."""


def runner_socket() -> str | None:
    """Return the runner's socket path when this process must go through the runner."""
    return os.getenv(SOCKET_ENV) or None


def request(action: str, attempt_dir: Path, script: str, *, timeout: float = 1800) -> dict[str, Any]:
    """Send one request, waiting while other tests finish first. The runner derives the folder itself from the run ID and attempt number."""
    match = _ATTEMPT_RE.fullmatch(attempt_dir.name)
    if match is None:
        raise RunnerError(f"Unexpected attempt folder name: {attempt_dir.name}")
    body = {"action": action, "run_id": attempt_dir.parent.name, "attempt": int(match[1]), "script": script}
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as conn:
            conn.settimeout(timeout)
            conn.connect(runner_socket() or "")
            conn.sendall(json.dumps(body).encode() + b"\n")
            with conn.makefile("rb") as handle:
                raw = handle.readline(MAX_REPLY_BYTES + 1)
        reply = json.loads(raw)
    except (OSError, ValueError) as exc:
        raise RunnerError(f"Runner unavailable: {type(exc).__name__}") from exc
    if not isinstance(reply, dict) or reply.get("refused"):
        reason = reply.get("refused") if isinstance(reply, dict) else "bad reply"
        raise RunnerError(f"Runner refused: {reason}")
    return reply
