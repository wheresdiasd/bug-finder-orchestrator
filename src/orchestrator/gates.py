"""The gates: the only place that decides whether a run may move to the next stage.

Each result calculates its decision from the evidence it holds. Nobody can pass a decision in,
so a result can never say "stop" and "continue" at the same time.
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field, computed_field

from src.orchestrator.schemas import BugIntent, RunStatus
from src.orchestrator.stage2_schemas import (
    DiagnosticReport,
    InvestigationSummary,
    ReproOutcome,
    ReproProof,
    TriageTag,
)

CODE_BUG_TAGS = frozenset({TriageTag.UI_FUNCTIONAL, TriageTag.DATA_STATE, TriageTag.CONFIG_ENV})
MIN_CONFIDENCE = 0.6


class GateClosedError(ValueError):
    """A stage was started although the gate before it said stop."""


class _GateResult(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Stage1Result(_GateResult):
    """Gate 1: only real bug reports go on to Stage 2."""

    intent: BugIntent

    @computed_field  # type: ignore[prop-decorator]
    @property
    def proceed_to_stage2(self) -> bool:
        """Return True when the report describes a bug."""
        return self.intent.is_bug_report

    @computed_field  # type: ignore[prop-decorator]
    @property
    def status(self) -> RunStatus:
        """Return not_a_bug, exploratory_fallback when details are missing, or complete."""
        if not self.proceed_to_stage2:
            return RunStatus.NOT_A_BUG
        has_missing = any(item.strip() for item in self.intent.missing_info)
        return RunStatus.EXPLORATORY_FALLBACK if has_missing else RunStatus.COMPLETE


class InvestigateResult(_GateResult):
    """Gate 2A: reproduction needs concrete findings, and a UI bug needs verified selectors."""

    summary: InvestigationSummary

    @property
    def needs_ui_selectors(self) -> bool:
        """Return True when a UI bug was found but none of its selectors were verified."""
        findings = self.summary.findings
        return findings is not None and findings.is_ui_bug and not any(s.strip() for s in findings.selectors)

    @computed_field  # type: ignore[prop-decorator]
    @property
    def proceed_to_reproduce(self) -> bool:
        """Return True when there is something concrete to reproduce."""
        findings = self.summary.findings
        if findings is None or self.needs_ui_selectors:
            return False
        return bool(findings.guilty_files or findings.selectors)

    @computed_field  # type: ignore[prop-decorator]
    @property
    def status(self) -> RunStatus:
        """Return complete, or escalated when a human must take over."""
        return RunStatus.COMPLETE if self.proceed_to_reproduce else RunStatus.ESCALATED


class Stage2Result(_GateResult):
    """Gate 2B: a fix needs proof from the sandbox and a confident code-bug diagnosis.

    `diagnosis` is the model's opinion. `proof` is what our own sandbox recorded.
    """

    diagnosis: DiagnosticReport
    proof: ReproProof | None = Field(default=None, exclude=True, repr=False)

    @computed_field  # type: ignore[prop-decorator]
    @property
    def repro_script_path(self) -> str | None:
        """Return the script that ran. It comes from the sandbox, never from the model."""
        return self.proof.repro_script_path if self.proof is not None else None

    @computed_field  # type: ignore[prop-decorator]
    @property
    def proceed_to_stage3(self) -> bool:
        """Return True when the bug was proven and is worth fixing in code."""
        return (
            self.proof is not None
            and self.proof.outcome == ReproOutcome.ASSERTION_FAILED
            and self.diagnosis.reproduced
            and self.diagnosis.triage_tag in CODE_BUG_TAGS
            and self.diagnosis.confidence >= MIN_CONFIDENCE
        )

    @computed_field  # type: ignore[prop-decorator]
    @property
    def status(self) -> RunStatus:
        """Return complete, or escalated when a human must take over."""
        return RunStatus.COMPLETE if self.proceed_to_stage3 else RunStatus.ESCALATED
