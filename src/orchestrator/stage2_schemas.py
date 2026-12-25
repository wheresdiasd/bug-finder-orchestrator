"""Pydantic schemas and enums for Stage 2 investigation, reproduction, and classification."""

from enum import Enum
from typing import Literal

from pydantic import BaseModel, Field

from src.sandbox.results import BoundaryType, PageEvidence, ReproOutcome


class TriageTag(str, Enum):
    """Defect categories assigned after browser reproduction evidence is collected."""

    UI_FUNCTIONAL = "ui_functional"
    DATA_STATE = "data_state"
    CONFIG_ENV = "config_env"
    INFRA_DEPENDENCY = "infra_dependency"
    UNREPRODUCIBLE = "unreproducible"
    OTHER = "other"


class BoundaryCrossing(BaseModel):
    """A single boundary crossing identified during codebase investigation."""

    boundary: BoundaryType
    component: str = Field(description="Component, endpoint, service, or env var at this boundary.")
    test_mode_hint: str = Field(
        default="",
        description="Documented test-mode flag, stub, or local config to exercise this boundary.",
    )
    blocking_signal: str = Field(
        default="",
        description="Observable DOM alert, disabled control, console error, or HTTP signal when blocked.",
    )


class AttemptReflection(BaseModel):
    """Structured diagnosis of why a single reproduction attempt failed."""

    what_failed: str = Field(description="Concise description of the step or assertion that failed.")
    likely_cause: str = Field(description="Most plausible reason supported by error and page evidence.")
    stopped_at_boundary: Literal[
        "ui_to_client",
        "client_to_backend",
        "app_to_third_party",
        "app_to_environment",
        "script_bug",
        "unknown",
    ] = "unknown"
    is_boundary_block: bool = Field(
        default=False,
        description="True only when evidence shows an external third-party or environment block.",
    )
    recommended_change: str = Field(
        description="Concrete change for the next repro attempt, or escalation rationale if blocked."
    )


class RetryAttemptRecord(BaseModel):
    """Audit record for one Playwright reproduction attempt inside the retry loop."""

    attempt: int
    model_used: str = ""
    script_summary: str = ""
    script_code: str = ""
    outcome: ReproOutcome
    exit_code: int
    error: str | None = None
    error_signature: str = ""
    page_evidence: PageEvidence | None = None
    reflection: AttemptReflection | None = None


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
    form_fields: list[str] = Field(
        default_factory=list,
        description="Verified form inputs, controls, or interactive fields involved in the flow.",
    )
    boundaries_crossed: list[BoundaryCrossing] = Field(
        default_factory=list,
        description="Boundaries traversed from UI trigger through client, backend, third-party, or environment.",
    )
    is_ui_bug: bool = Field(
        default=True,
        description="True when the reported bug has a user-visible UI trigger or state.",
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
    feature_map_draft: str | None = Field(
        default=None,
        description="Optional proposed feature_map.md update when the repository map is missing or stale.",
    )


class ReproScript(BaseModel):
    """LLM-generated Playwright repro.py module executed inside Docker."""

    summary: str = Field(description="Short description of what repro.py checks.")
    code: str = Field(min_length=20, description="Complete Python source defining repro(page, target_url).")


class ProofMatch(str, Enum):
    """Whether the failed check shows the bug the user reported."""

    SAME_FAILURE = "same_failure"
    DIFFERENT_FAILURE = "different_failure"
    UNCLEAR = "unclear"


class DiagnosticReport(BaseModel):
    """The model's classification. Facts that our own code knows do not belong here."""

    proof_match: ProofMatch = Field(description="Does the failed check show the bug the user reported?")
    reproduced: bool = Field(description="True only when proof.outcome is 'assertion_failed'.")
    triage_tag: TriageTag
    confidence: float = Field(ge=0.0, le=1.0)
    guilty_files: list[str] = Field(default_factory=list)
    evidence_summary: str = Field(description="Concise summary of code and browser proof.")
