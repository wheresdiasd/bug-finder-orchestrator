"""Append-only structured JSONL event logger."""

from collections.abc import Mapping
from datetime import datetime, timezone
from enum import Enum
import json
from pathlib import Path
import sys

from langchain_core.messages.ai import UsageMetadata
from pydantic import JsonValue

from src.orchestrator.redaction import hide_secrets, hide_secrets_in_text
from src.orchestrator.schemas import EventType, StageName


def safe_error_text(exc: BaseException) -> str:
    """Return str(exc) without raising if the exception's __str__ fails."""
    try:
        return str(exc).strip() or type(exc).__name__
    except Exception:
        return f"<{type(exc).__name__} str() failed>"


def write_stderr(text: str) -> None:
    """Best-effort write to stderr; never raise if stderr is closed or has no reader."""
    try:
        sys.stderr.write(text)
        sys.stderr.flush()
    except Exception:
        pass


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
                write_stderr(f"Warning: could not write event log {self.path}: {hide_secrets_in_text(safe_error_text(exc))}\n")
        return record


def log_stage(
    logger: EventLogger | None, run_id: str, stage: StageName, event: EventType, payload: dict[str, JsonValue]
) -> None:
    """Log a stage event when the run has a log file."""
    if logger is not None:
        logger.log(run_id, stage, event, payload)
