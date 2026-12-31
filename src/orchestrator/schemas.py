"""Pydantic schemas and domain enums for Stage 1 extraction and gating."""

from enum import Enum
from pydantic import BaseModel, Field


class StageName(str, Enum):
    """Named pipeline stages used for routing and event logging."""

    EXTRACT_INTENT = "extract_intent"
    INVESTIGATE = "investigate"
    REPRODUCE = "reproduce"
    CLASSIFY = "classify"


class RunStatus(str, Enum):
    """Lifecycle status values tracked across SharedState and Stage 1."""

    INITIALIZED = "initialized"
    COMPLETE = "complete"
    DETAILS_MISSING = "details_missing"
    NOT_A_BUG = "not_a_bug"
    NEEDS_A_PERSON = "needs_a_person"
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


class ReportSummary(BaseModel):
    """Structured reproduction intent extracted from a bug report."""

    is_bug_report: bool = Field(
        default=True,
        description="False for greetings, nonsense, or feature/design change requests.",
    )
    page: str = Field(description="Target page, route, or UI component.")
    expected_behavior: str = Field(description="Behavior the user expected.")
    actual_behavior: str = Field(description="Observed buggy behavior.")
    possible_failure: str = Field(
        description="What could fail. Lists every possible step when the report does not say which one failed."
    )
    missing_info: list[str] = Field(
        default_factory=list,
        description="Reproduction details missing from the report.",
    )
