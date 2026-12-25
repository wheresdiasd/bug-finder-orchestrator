"""Append-only structured JSONL event logger."""

from datetime import datetime, timezone
from enum import Enum
import json
import os
from pathlib import Path
import re
from typing import Any

from src.orchestrator.schemas import EventType, StageName


_SECRET_NAME = re.compile(r"(KEY|TOKEN|SECRET|PASSWORD)$")
_KEY_FORMATS = re.compile(
    r"\b(?:sk-|lsv2_|gh[pousr]_|github_pat_)[A-Za-z0-9_-]{16,}|\bAIza[A-Za-z0-9_-]{30,}|\bAKIA[A-Z0-9]{16}\b"
)


def hide_secrets(text: str) -> str:
    """Replace this process's own keys, and anything shaped like a common key."""
    for name, value in os.environ.items():
        if len(value) >= 12 and _SECRET_NAME.search(name):
            text = text.replace(value, "[hidden]")
    return _KEY_FORMATS.sub("[hidden]", text)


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
            handle.write(hide_secrets(json.dumps(record)) + "\n")
        return record
