"""Pydantic schemas and triage enum for Stage 2 reproduction and classification."""

from enum import Enum
from typing import Literal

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


class ReproStep(BaseModel):
    """One declarative browser action or assertion executed by Playwright."""

    action: Literal[
        "goto",
        "scroll",
        "click",
        "fill",
        "press",
        "wait_ms",
        "assert_visible",
        "assert_text",
        "assert_url_contains",
    ]
    selector: str | None = Field(default=None, description="CSS selector for element actions.")
    value: str | None = Field(default=None, description="Route, text, key, scroll offset, or expected value.")
    timeout_ms: int = Field(default=3000, ge=100, le=30000)


class ReproPlan(BaseModel):
    """Declarative, replayable Playwright reproduction plan for Step B and Stage 4."""

    summary: str = Field(description="Short description of what this repro checks.")
    steps: list[ReproStep] = Field(min_length=1, max_length=15)


class DiagnosticReport(BaseModel):
    """Evidence-backed classification produced by Step C of Stage 2."""

    reproduced: bool = Field(description="True only if Playwright confirmed the reported failure.")
    triage_tag: TriageTag
    confidence: float = Field(ge=0.0, le=1.0)
    guilty_files: list[str] = Field(default_factory=list)
    evidence_summary: str = Field(description="Concise summary of code and browser proof.")
    repro_plan_path: str | None = None


class Stage2Result(BaseModel):
    """Outcome of Stage 2 reproduction, classification, and Gate 2 routing."""

    status: Literal[RunStatus.COMPLETE, RunStatus.ESCALATED]
    proceed_to_stage3: bool
    diagnosis: DiagnosticReport
