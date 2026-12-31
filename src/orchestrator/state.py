"""Shared pipeline state passed across orchestrator stages."""

from typing import TypedDict
from uuid import uuid4

from src.orchestrator.schemas import BugReportInput, ReportSummary, RunStatus
from src.orchestrator.stage2_schemas import Attempt


class SharedState(TypedDict):
    """Mutable state dictionary carried through the orchestrator pipeline."""

    run_id: str
    report: BugReportInput
    summary: ReportSummary | None
    attempts: list[Attempt]
    status: RunStatus


def create_initial_state(
    report: BugReportInput,
    run_id: str | None = None,
) -> SharedState:
    """Create a clean initial SharedState for a bug report run."""
    return SharedState(
        run_id=run_id or uuid4().hex[:12],
        report=report,
        summary=None,
        attempts=[],
        status=RunStatus.INITIALIZED,
    )
