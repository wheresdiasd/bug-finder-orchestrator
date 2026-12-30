"""Append-only structured JSONL event logger."""

from datetime import datetime, timezone
from enum import Enum
import json
from pathlib import Path
import sys
from typing import Any

from src.orchestrator.redaction import hide_secrets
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
        stage: StageName | str,
        event: EventType | str,
        payload: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Append one structured event record to the JSONL log file."""
        record: dict[str, Any] = {
            "ts": datetime.now(timezone.utc).isoformat(),
            "run_id": run_id,
            "stage": stage.value if isinstance(stage, Enum) else stage,
            "event": event.value if isinstance(event, Enum) else event,
            "payload": payload or {},
        }
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self.path.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(hide_secrets(record)) + "\n")
        except Exception as exc:
            if not self._warned:
                self._warned = True
                write_stderr(f"Warning: could not write event log {self.path}: {hide_secrets(safe_error_text(exc))}\n")
        return record
