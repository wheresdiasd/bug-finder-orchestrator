"""Pydantic schemas and enums for Stage 2 investigation, reproduction, and classification."""

from enum import Enum
from typing import Any, Literal

from pydantic import BaseModel, Field

from src.orchestrator.schemas import RunStatus


class TriageTag(str, Enum):
    """Defect categories assigned after browser reproduction evidence is collected."""

    UI_FUNCTIONAL = "ui_functional"
    DATA_STATE = "data_state"
    CONFIG_ENV = "config_env"
    INFRA_DEPENDENCY = "infra_dependency"
    UNREPRODUCIBLE = "unreproducible"
    OTHER = "other"


class ReproOutcome(str, Enum):
    """Strict reproduction outcomes mapped from container exit codes (0/1/2/3)."""

    PASSED = "passed"
    ASSERTION_FAILED = "assertion_failed"
    SCRIPT_ERROR = "script_error"
    ENV_ERROR = "env_error"


class InvestigationFindings(BaseModel):
    """Concrete codebase findings needed to run Playwright reproduction."""

    guilty_files: list[str] = Field(
        default_factory=list,
        description="Relative file paths most likely responsible for the bug.",
    )
    route: str = Field(
        default="/",
        description="Relative route or hash path to load in Playwright.",
    )
    selectors: list[str] = Field(
        default_factory=list,
        description="Concrete CSS or text selectors observed in the codebase.",
    )
    repro_hypothesis: str = Field(
        description="Concrete hypothesis for how to trigger and verify the failure.",
    )


class InvestigationSummary(BaseModel):
    """Structured output of investigate: findings is None when nothing actionable was found."""

    findings: InvestigationFindings | None = Field(
        default=None,
        description="Populated only when matching files, routes, or selectors were found; None otherwise.",
    )
    reason: str = Field(
        default="",
        description="Brief explanation of the findings, or why no actionable findings exist.",
    )


class InvestigateResult(BaseModel):
    """Outcome of the investigation node and Gate 2A findings check."""

    status: Literal[RunStatus.COMPLETE, RunStatus.ESCALATED]
    proceed_to_reproduce: bool
    summary: InvestigationSummary


class ReproScript(BaseModel):
    """LLM-generated Playwright repro.py module executed inside Docker."""

    summary: str = Field(description="Short description of what repro.py checks.")
    code: str = Field(min_length=20, description="Complete Python source defining repro(page, target_url).")


class ReproProof(BaseModel):
    """Typed proof parsed from a single containerized Playwright attempt."""

    outcome: ReproOutcome
    exit_code: int
    error: str | None = None
    attempt: int = Field(default=1, ge=1)
    repro_script_path: str
    artifacts_dir: str
    failure_screenshot_path: str | None = None
    trace_path: str | None = None
    console_errors: list[dict[str, Any]] = Field(default_factory=list)
    network_errors: list[dict[str, Any]] = Field(default_factory=list)


class DiagnosticReport(BaseModel):
    """Evidence-backed classification produced by Step C of Stage 2."""

    reproduced: bool = Field(description="True only when proof.outcome is 'assertion_failed'.")
    triage_tag: TriageTag
    confidence: float = Field(ge=0.0, le=1.0)
    guilty_files: list[str] = Field(default_factory=list)
    evidence_summary: str = Field(description="Concise summary of code and browser proof.")
    repro_script_path: str | None = None


class Stage2Result(BaseModel):
    """Outcome of Stage 2 reproduction, classification, and Gate 2 routing."""

    status: Literal[RunStatus.COMPLETE, RunStatus.ESCALATED]
    proceed_to_stage3: bool
    diagnosis: DiagnosticReport
