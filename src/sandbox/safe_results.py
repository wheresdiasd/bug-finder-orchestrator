"""Read files written by an untrusted browser test without following links.

The test script controls everything in its attempt folder. A link there, including one that replaces
the artifacts folder itself, could point at a key file, so every step is opened with O_NOFOLLOW.
"""

from __future__ import annotations

import os
import stat
from pathlib import Path

MAX_TEXT_BYTES = 2 * 1024 * 1024


def _open_regular(artifacts_dir: Path, name: str) -> int | None:
    if "/" in name or name in ("", ".", ".."):
        raise ValueError(f"Invalid result file name: {name!r}")
    fds: list[int] = []
    try:
        fds.append(os.open(artifacts_dir.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW))
        fds.append(os.open(artifacts_dir.name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fds[0]))
        fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fds[1])
    except OSError:
        return None
    finally:
        for open_fd in fds:
            os.close(open_fd)
    if not stat.S_ISREG(os.fstat(fd).st_mode):
        os.close(fd)
        return None
    return fd


def is_result_file(artifacts_dir: Path, name: str) -> bool:
    """Return True only for a regular file that is not reached through a link."""
    fd = _open_regular(artifacts_dir, name)
    if fd is None:
        return False
    os.close(fd)
    return True


def read_result_text(artifacts_dir: Path, name: str, *, truncate: bool = False) -> str | None:
    """Return the file's text, or None if it is missing, a link, not a regular file, or too large."""
    fd = _open_regular(artifacts_dir, name)
    if fd is None:
        return None
    try:
        with os.fdopen(fd, "rb") as handle:
            data = handle.read(MAX_TEXT_BYTES + 1)
    except OSError:
        return None
    if len(data) > MAX_TEXT_BYTES:
        if not truncate:
            return None
        data = data[:MAX_TEXT_BYTES]
    return data.decode("utf-8", errors="replace")
