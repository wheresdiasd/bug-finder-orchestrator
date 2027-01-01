"""Ask the runner to start a browser test. The bug finder has no Docker access of its own."""

from __future__ import annotations

import json
import os
import re
import socket
from pathlib import Path

from src.sandbox.check_spec import CheckSpec, check_spec_to_dict
from src.sandbox.launch import REFUSED, ContainerResult, RunRequest

SOCKET_ENV = "BF_RUNNER_SOCKET"
MAX_REPLY_BYTES = 256 * 1024
_ATTEMPT_RE = re.compile(r"attempt_([1-9][0-9]?)")


class RunnerError(RuntimeError):
    """The runner refused the request or could not be reached."""


def runner_socket() -> str | None:
    """Return the runner's socket path when this process must go through the runner."""
    return os.getenv(SOCKET_ENV) or None


def _exit_code(value: object) -> int:
    """Read the exit code the way int() reads it, so a number sent as text counts too."""
    if isinstance(value, (str, int, float)):
        return int(value)
    # The text int() itself gives for a value it can't read.
    raise TypeError(
        f"int() argument must be a string, a bytes-like object or a real number, not '{type(value).__name__}'"
    )


def _text(value: object) -> str:
    """Return the text, or no text when the runner sent null or something that is not text."""
    return value if isinstance(value, str) else ""


def parse_reply(reply: object) -> ContainerResult:
    """Turn the runner's decoded reply into a ContainerResult. This is the only place that reads its keys.

    The runner is ours, but its bytes are checked all the same. A reply without one of the fields raises
    KeyError, and an exit code that int() can't read raises what int() raises.
    """
    if not isinstance(reply, dict) or reply.get(REFUSED):
        reason = reply.get(REFUSED) if isinstance(reply, dict) else "bad reply"
        raise RunnerError(f"Runner refused: {reason}")
    fields: dict[str, object] = reply
    exit_code = _exit_code(fields["exit_code"])
    stdout, stderr, timeout_error = fields["stdout"], fields["stderr"], fields["timeout_error"]
    return ContainerResult(
        exit_code=exit_code,
        stdout=_text(stdout),
        stderr=_text(stderr),
        # Anything but null means the test was stopped, so a value that is not text stays "stopped".
        timeout_error=None if timeout_error is None else _text(timeout_error),
    )


def request(action: str, attempt_dir: Path, check: CheckSpec, *, timeout: float = 1800) -> ContainerResult:
    """Send one request, waiting while other tests finish first. The runner derives the folder itself from the run ID and attempt number."""
    match = _ATTEMPT_RE.fullmatch(attempt_dir.name)
    if match is None:
        raise RunnerError(f"Unexpected attempt folder name: {attempt_dir.name}")
    body = RunRequest(
        action=action,
        run_id=attempt_dir.parent.name,
        attempt=int(match[1]),
        check=check_spec_to_dict(check),
    )
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as conn:
            conn.settimeout(timeout)
            conn.connect(runner_socket() or "")
            conn.sendall(json.dumps(body._asdict(), allow_nan=False).encode() + b"\n")
            with conn.makefile("rb") as handle:
                raw = handle.readline(MAX_REPLY_BYTES + 1)
        reply: object = json.loads(raw)
    except (OSError, ValueError) as exc:
        raise RunnerError(f"Runner unavailable: {type(exc).__name__}") from exc
    return parse_reply(reply)
