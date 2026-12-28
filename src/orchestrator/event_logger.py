"""Append-only structured JSONL event logger."""

from datetime import datetime, timezone
from enum import Enum
import json
from pathlib import Path
from typing import Any

from src.orchestrator.redaction import hide_secrets
from src.orchestrator.schemas import EventType, StageName


class EventLogger:
    """Writes structured pipeline lifecycle events as JSONL lines."""

    def __init__(self, path: str | Path) -> None:
        """Initialize the logger targeting a JSONL file path."""
        self.path = Path(path)

    def log(
        self,
        run_id: str,
        stage: StageName | str,
        event: EventType | str,
        payload: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Append one structured event record to the JSONL log file."""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        record: dict[str, Any] = {
            "ts": datetime.now(timezone.utc).isoformat(),
            "run_id": run_id,
            "stage": stage.value if isinstance(stage, Enum) else stage,
            "event": event.value if isinstance(event, Enum) else event,
            "payload": payload or {},
        }
        with self.path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(hide_secrets(record)) + "\n")
        return record
