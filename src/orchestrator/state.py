"""Shared pipeline state passed across orchestrator stages."""

from typing import TypedDict
from uuid import uuid4

from src.orchestrator.finished_run import StepUse
from src.orchestrator.prompt_registry import PromptSpec
from src.orchestrator.schemas import BugReportInput, ReportSummary, RunStatus, StageName
from src.orchestrator.stage2_schemas import Attempt


class SharedState(TypedDict):
    """Mutable state dictionary carried through the orchestrator pipeline."""

    run_id: str
    report: BugReportInput
    summary: ReportSummary | None
    attempts: list[Attempt]
    status: RunStatus
    # Saved with the run: which model and prompt each step used, the stage working now, and the feature map read.
    steps: list[StepUse]
    current_stage: StageName | None
    feature_map: str | None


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
        steps=[],
        current_stage=None,
        feature_map=None,
    )


def start_step(state: SharedState, stage: StageName, prompt: PromptSpec, model: str) -> None:
    """Note that a step started, with the prompt it loaded and the model it is set to use."""
    state["current_stage"] = stage
    state["steps"].append(
        StepUse(
            sequence=len(state["steps"]) + 1,
            step=stage,
            model=model,
            prompt_version=prompt.version,
            prompt_hash=prompt.content_hash,
        )
    )
