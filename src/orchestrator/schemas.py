"""Pydantic schemas and domain enums for Stage 1 extraction and gating."""

from enum import Enum
from typing import Literal

from pydantic import BaseModel, Field


class StageName(str, Enum):
    """Named pipeline stages used for routing and event logging."""

    EXTRACT_INTENT = "extract_intent"
    INVESTIGATE = "investigate"
    REPRODUCE = "reproduce"
    CLASSIFY = "classify"
    REPRO_CLASSIFY = "repro_classify"
    PLAN_FIX = "plan_fix"
    FIX_VERIFY = "fix_verify"


class RunStatus(str, Enum):
    """Lifecycle status values tracked across SharedState and Stage 1."""

    INITIALIZED = "initialized"
    COMPLETE = "complete"
    EXPLORATORY_FALLBACK = "exploratory_fallback"
    NOT_A_BUG = "not_a_bug"
    ESCALATED = "escalated"
    FAILED = "failed"


class EventType(str, Enum):
    """Structured lifecycle event names written to the JSONL log."""

    STAGE_STARTED = "stage_started"
    STAGE_COMPLETED = "stage_completed"
    STAGE_FAILED = "stage_failed"


class BugReportInput(BaseModel):
    """Raw bug report payload supplied to the orchestrator."""

    text: str
    image_path: str | None = None


class BugIntent(BaseModel):
    """Structured reproduction intent extracted from a bug report."""

    is_bug_report: bool = Field(
        default=True,
        description="False for greetings, nonsense, or feature/design change requests.",
    )
    page: str = Field(description="Target page, route, or UI component.")
    expected_behavior: str = Field(description="Behavior the user expected.")
    actual_behavior: str = Field(description="Observed buggy behavior.")
    possible_failure: str = Field(
        description="Most likely failure hypothesis to probe in Stage 2."
    )
    missing_info: list[str] = Field(
        default_factory=list,
        description="Reproduction details missing from the report.",
    )


class Stage1Result(BaseModel):
    """Outcome of Stage 1 intent extraction and readiness routing."""

    status: Literal[RunStatus.COMPLETE, RunStatus.EXPLORATORY_FALLBACK, RunStatus.NOT_A_BUG]
    proceed_to_stage2: bool = True
    intent: BugIntent
