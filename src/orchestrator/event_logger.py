"""Append-only structured JSONL event logger."""

from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from datetime import datetime, timezone
from enum import Enum
import json
import os
from pathlib import Path
import sys
import traceback
from types import TracebackType
from typing import TYPE_CHECKING

from pydantic import JsonValue

from src.orchestrator.redaction import hide_secrets, hide_secrets_in_text
from src.orchestrator.schemas import EventType, RunStatus, StageName

if TYPE_CHECKING:
    from langchain_core.messages.ai import UsageMetadata

    from src.orchestrator.state import SharedState


def safe_error_text(exc: BaseException) -> str:
    """Return str(exc) without raising if the exception's __str__ fails."""
    try:
        return str(exc).strip() or type(exc).__name__
    except Exception:
        return f"<{type(exc).__name__} str() failed>"


def write_stderr(text: str) -> None:
    """Write to stderr with keys hidden. Never raise if stderr is closed or has no reader."""
    try:
        sys.stderr.write(hide_secrets_in_text(text))
        sys.stderr.flush()
    except Exception:
        pass


def traceback_text(exc: BaseException) -> str:
    """Return the full traceback of exc. It can hold keys, so give it only to the event log or write_stderr."""
    return "".join(traceback.format_exception(exc))


def print_crash(kind: type[BaseException], exc: BaseException, trace: TracebackType | None) -> None:
    """Print a crash as Python does, with keys hidden. `load_keys` makes this the process's `sys.excepthook`."""
    write_stderr(traceback_text(exc))


@contextmanager
def stdout_for_one_answer() -> Iterator[Callable[[bytes], None]]:
    """Send everything written to stdout to stderr instead, and yield the one writer that still reaches stdout.

    Python's `print`, a C library's `write(1, ...)` and a child process all go to stderr, so the
    reader of stdout gets only what the writer wrote. Stdout comes back when the block ends.
    """
    saved = os.dup(1)
    os.set_inheritable(saved, False)
    os.dup2(2, 1)
    old_stdout, sys.stdout = sys.stdout, sys.stderr

    def write(data: bytes) -> None:
        view = memoryview(data)
        while view:
            view = view[os.write(saved, view):]

    try:
        yield write
    finally:
        sys.stdout.flush()
        sys.stdout = old_stdout
        os.dup2(saved, 1)
        os.close(saved)


class EventLogger:
    """Writes structured pipeline lifecycle events as JSONL lines."""

    def __init__(self, path: str | Path) -> None:
        """Initialize the logger targeting a JSONL file path."""
        self.path = Path(path)
        self._warned = False

    def log(
        self,
        run_id: str,
        stage: StageName,
        event: EventType,
        payload: dict[str, JsonValue] | None = None,
    ) -> dict[str, object]:
        """Append one stage event to the JSONL log file, and return the record."""
        return self._append(run_id, stage, event, payload or {})

    def log_usage(self, run_id: str, models: dict[str, UsageMetadata]) -> None:
        """Append what the whole run used from each model. It belongs to no stage."""
        self._append(run_id, "run", "usage", {"models": models})

    def _append(self, run_id: str, stage: str, event: str, payload: Mapping[str, object]) -> dict[str, object]:
        record: dict[str, object] = {
            "ts": datetime.now(timezone.utc).isoformat(),
            "run_id": run_id,
            # A StageName or EventType is written as its value, and any other text as it is.
            "stage": stage.value if isinstance(stage, Enum) else stage,
            "event": event.value if isinstance(event, Enum) else event,
            "payload": payload,
        }
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self.path.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(hide_secrets(record)) + "\n")
        except Exception as exc:
            if not self._warned:
                self._warned = True
                write_stderr(f"Warning: could not write event log {self.path}: {safe_error_text(exc)}\n")
        return record


def log_stage(
    logger: EventLogger | None, run_id: str, stage: StageName, event: EventType, payload: dict[str, JsonValue]
) -> None:
    """Log a stage event when the run has a log file."""
    if logger is not None:
        logger.log(run_id, stage, event, payload)


@contextmanager
def failure_logged(state: SharedState, logger: EventLogger | None, stage: StageName) -> Iterator[None]:
    """Mark the run as failed and log the whole error when the work inside raises. The error goes on to the caller."""
    try:
        yield
    except Exception as exc:
        state["status"] = RunStatus.FAILED
        log_stage(logger, state["run_id"], stage, EventType.STAGE_FAILED, {
            "error_type": type(exc).__name__,
            "error": safe_error_text(exc),
            "traceback": traceback_text(exc),
        })
        raise
