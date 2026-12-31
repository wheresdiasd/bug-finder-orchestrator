"""Pydantic schemas and enums for Stage 2: the page steps, the opinion, and the code behind a failure."""

from __future__ import annotations

from enum import Enum

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from src.orchestrator.event_logger import safe_error_text
from src.orchestrator.redaction import hide_secrets_in_text
from src.orchestrator.schemas import StageName
from src.sandbox.results import AttemptOutcome, BrowserRecord

_MAX_STAGE_ERROR_CHARS = 1000


class TriageTag(str, Enum):
    """Defect categories assigned after browser reproduction evidence is collected."""

    UI_FUNCTIONAL = "ui_functional"
    DATA_STATE = "data_state"
    CONFIG_ENV = "config_env"
    INFRA_DEPENDENCY = "infra_dependency"
    OTHER = "other"


class StepAction(str, Enum):
    """Everything a page step can do. The first four act like a user, the others check the page."""

    CLICK = "click"
    TYPE = "type"
    CHOOSE = "choose"
    PRESS = "press"
    SEE = "see"
    NOT_SEE = "not_see"
    TEXT = "text"
    ADDRESS = "address"
    ATTRIBUTE = "attribute"


class Step(BaseModel):
    """One thing a user does or sees. It is data, so the model never writes code."""

    action: StepAction = Field(
        description=(
            "click, type (value: the text), choose (value: the option), press (value: the key, such as Escape), "
            "see (the element is visible), not_see (it is hidden or gone), text (the element contains value), "
            "address (the page address contains value), attribute (value: such as aria-expanded=true)."
        )
    )
    name: str = Field(
        default="",
        description="The element, exactly as the feature map names it: a data-testid, or an id such as #total. Empty for address.",
    )
    value: str = Field(default="", description="See action. Empty for click, see and not_see.")

    def describe(self) -> str:
        """Return the step as short plain text."""
        return " ".join(part for part in (self.action.value, self.name, repr(self.value) if self.value else "") if part)


class WayIn(BaseModel):
    """One way a user can reach the feature."""

    label: str = Field(description="Where the user starts, such as 'header button' or 'direct link'.")
    route: str = Field(default="/", description="The address to open first, starting with /.")
    steps: list[Step] = Field(
        default_factory=list, description="From the opened page until the feature shows, ending with a check that it does."
    )


class CheckPlan(BaseModel):
    """What to try on the page. Every way in is followed by the same shared steps."""

    ways_in: list[WayIn] = Field(
        default_factory=list, description="Only the way the report names. All of them, up to 5, when it names none."
    )
    then: list[Step] = Field(
        default_factory=list, description="The steps after getting in, up to the expected result. The last one is a check."
    )
    phone_screen: bool = Field(default=False, description="True when the feature or the report needs a narrow screen.")
    cannot_test: str = Field(
        default="", description="Why the page can't be tested, when the feature map does not contain this feature. Else empty."
    )


class Attempt(BaseModel):
    """What happened when our code tried one way in."""

    label: str
    steps: list[str]
    failed_step: int | None = None
    script: str
    record: BrowserRecord

    @model_validator(mode="after")
    def _failed_step_is_a_step(self) -> Attempt:
        if self.failed_step is not None and not 0 <= self.failed_step < len(self.steps):
            raise ValueError("failed_step must be the position of one of the steps")
        return self

    def describe(self) -> str:
        """Return the way with the result of each step."""
        if self.record.outcome == AttemptOutcome.PASSED:
            return f"{self.label}: every step worked ({'; '.join(self.steps)})"
        raw_why = next(iter((self.record.error or "").splitlines()), "no error was recorded")
        why = hide_secrets_in_text(raw_why)[:200]
        if self.failed_step is None:
            return f"{self.label}: could not be tried ({why})"
        worked = "; ".join(self.steps[: self.failed_step]) or "none"
        failed = f"{self.label}: FAILED at '{self.steps[self.failed_step]}'. Steps that worked before it: {worked}"
        return f"{failed}. {why}" if self.record.outcome == AttemptOutcome.SETUP_BLOCKED else failed


class ProblemMatch(str, Enum):
    """Whether the failed check shows the bug the user reported."""

    SAME_PROBLEM = "same_problem"
    DIFFERENT_PROBLEM = "different_problem"
    UNCLEAR = "unclear"


class FailureOpinion(BaseModel):
    """The model's judgement of a failed step. Facts that our own code knows do not belong here."""

    problem_match: ProblemMatch = Field(description="Does the failed step show the bug the user reported?")
    triage_tag: TriageTag
    confidence: float = Field(ge=0.0, le=1.0)
    evidence_summary: str = Field(description="Which step failed and what the page showed, quoting the evidence.")


class CodeQuote(BaseModel):
    """A place in the code that causes the failure. The quote is checked against the file."""

    file: str = Field(description="Path of the source file from the repository root.")
    quote: str = Field(description="One line copied exactly from that file, without its line number.")
    why: str = Field(description="How this line makes the step fail.")


class SuspectedCode(BaseModel):
    """Where the code goes wrong for the step that failed."""

    causes: list[CodeQuote] = Field(
        default_factory=list,
        description="Only code that must change to fix the failed step, most likely first. Empty when it was not found.",
    )
    reason: str = Field(default="", description="Short explanation, or what was checked when nothing was found.")


class QuoteCheckedCode(SuspectedCode):
    """A SuspectedCode in which every quote was found in its file. Only the quote check in investigate.py builds one."""


class StageFailure(BaseModel):
    """A recoverable model, transport, or parsing failure recorded when a stage stops early."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    stage: StageName
    error_type: str
    error: str

    @field_validator("error", mode="after")
    @classmethod
    def _redact_error(cls, value: str) -> str:
        text = hide_secrets_in_text(value).strip()
        if len(text) > _MAX_STAGE_ERROR_CHARS:
            return f"{text[:_MAX_STAGE_ERROR_CHARS]}...[truncated]"
        return text

    @classmethod
    def from_exception(cls, stage: StageName, exc: Exception) -> StageFailure:
        """Build a redacted failure record from a caught stage exception."""
        return cls(stage=stage, error_type=type(exc).__name__, error=safe_error_text(exc))
