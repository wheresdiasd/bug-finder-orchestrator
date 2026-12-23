"""Shared pipeline state passed across orchestrator stages."""

from typing import Any, TypedDict
from uuid import uuid4

from src.orchestrator.schemas import BugIntent, BugReportInput, RunStatus


class SharedState(TypedDict):
    """Mutable state dictionary carried through the orchestrator pipeline."""

    run_id: str
    report: BugReportInput
    intent: BugIntent | None
    diagnosis: dict[str, Any] | None
    repro_history: list[dict[str, Any]]
    fix_plan: dict[str, Any] | None
    scratchpad: dict[str, Any]
    status: RunStatus


def create_initial_state(
    report: BugReportInput,
    run_id: str | None = None,
) -> SharedState:
    """Create a clean initial SharedState for a bug report run."""
    return SharedState(
        run_id=run_id or uuid4().hex[:12],
        report=report,
        intent=None,
        diagnosis=None,
        repro_history=[],
        fix_plan=None,
        scratchpad={},
        status=RunStatus.INITIALIZED,
    )
