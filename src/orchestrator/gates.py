"""The gates: the only place that decides whether a run may move to the next stage.

Each result calculates its decision from the evidence it holds. Nobody can pass a decision in,
so a result can never say "stop" and "continue" at the same time.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, SerializerFunctionWrapHandler, computed_field, model_serializer

from src.orchestrator.schemas import BugIntent, RunStatus, StageName
from src.orchestrator.stage2_schemas import ConfirmedCause, DiagnosticReport, ProofMatch, StageFailure, TriageTag, WayResult
from src.sandbox.results import ReproOutcome

CODE_BUG_TAGS = frozenset({TriageTag.UI_FUNCTIONAL, TriageTag.DATA_STATE})
# A missing server, setting or outside service needs a person to fix the setup, not the code.
SETUP_TAGS = frozenset({TriageTag.CONFIG_ENV, TriageTag.INFRA_DEPENDENCY})
NoBugReason = Literal[
    "nothing_was_run",
    "not_reproduced",
    "setup_problem",
    "could_not_test",
    "not_judged",
    "proof_does_not_match_report",
    "not_a_code_bug",
]
StopReason = Literal[
    NoBugReason,
    "code_not_found",
    "extract_intent_failed",
    "code_search_failed",
    "reproduce_failed",
    "classify_failed",
    "plan_fix_failed",
    "fix_verify_failed",
]


def _stage_error_reason(stage: StageName) -> StopReason:
    # mypy reports a missing return here when a new stage has no reason.
    match stage:
        case StageName.EXTRACT_INTENT:
            return "extract_intent_failed"
        case StageName.INVESTIGATE:
            return "code_search_failed"
        case StageName.REPRODUCE:
            return "reproduce_failed"
        case StageName.CLASSIFY:
            return "classify_failed"
        case StageName.PLAN_FIX:
            return "plan_fix_failed"
        case StageName.FIX_VERIFY:
            return "fix_verify_failed"


class _GateResult(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Stage1Result(_GateResult):
    """Gate 1: only real bug reports go on to Stage 2."""

    intent: BugIntent

    @computed_field
    @property
    def proceed_to_stage2(self) -> bool:
        """Return True when the report describes a bug."""
        return self.intent.is_bug_report

    @computed_field
    @property
    def status(self) -> RunStatus:
        """Return not_a_bug, exploratory_fallback when details are missing, or complete."""
        if not self.proceed_to_stage2:
            return RunStatus.NOT_A_BUG
        has_missing = any(item.strip() for item in self.intent.missing_info)
        return RunStatus.EXPLORATORY_FALLBACK if has_missing else RunStatus.COMPLETE


class Stage2Result(_GateResult):
    """Gate 2: a fix needs a failed step that matches the report, a code-bug judgement, and a quoted line of code.

    `ways` is what our own sandbox recorded. `diagnosis` is the model's opinion. `cause` is the model's
    answer after every quote in it was checked against the files. `stage_error` records a recoverable
    later-stage failure so earlier evidence is kept without looking like a full success.
    """

    ways: list[WayResult] = Field(default_factory=list, exclude=True, repr=False)
    other_round_ways: list[WayResult] = Field(default_factory=list, exclude=True, repr=False)
    diagnosis: DiagnosticReport | None = None
    diagnosis_round: int | None = None
    cause: ConfirmedCause | None = None
    not_tested_because: str = ""
    stage_error: StageFailure | None = None

    @model_serializer(mode="wrap")
    def _serialize(self, handler: SerializerFunctionWrapHandler) -> dict[str, object]:
        # Only keys are removed here. The values are whatever pydantic wrote, and are never read.
        data: dict[str, object] = handler(self)
        if self.stage_error is None:
            data.pop("stage_error", None)
            data.pop("rounds_tried", None)
            data.pop("diagnosis_round", None)
        else:
            if not self.other_round_ways:
                data.pop("rounds_tried", None)
            if self.diagnosis_round is None:
                data.pop("diagnosis_round", None)
        return data

    # A copy with a changed field is only made through the methods below. See ReproProof.
    def with_other_round(self, ways: list[WayResult]) -> Stage2Result:
        """Return this result with the other round's browser results kept beside it."""
        return self.model_copy(update={"other_round_ways": ways})

    def judged_in_round(self, round_num: int) -> Stage2Result:
        """Return this result with the round its judgement belongs to."""
        return self.model_copy(update={"diagnosis_round": round_num})

    def with_cause(self, cause: ConfirmedCause) -> Stage2Result:
        """Return this result with the confirmed code behind the failure."""
        return self.model_copy(update={"cause": cause})

    def not_tested(self, because: str) -> Stage2Result:
        """Return this result with the reason a later round could not test the page."""
        return self.model_copy(update={"not_tested_because": because})

    def stopped_by(self, failure: StageFailure, other_round_ways: list[WayResult]) -> Stage2Result:
        """Return this result with the stage failure that ended the run."""
        return self.model_copy(update={"other_round_ways": other_round_ways, "stage_error": failure})

    @property
    def shown(self) -> WayResult | None:
        """Return the result that decides the run: a failed step first, then a setup problem."""
        order = (ReproOutcome.ASSERTION_FAILED, ReproOutcome.BOUNDARY_BLOCKED)
        found = [way for outcome in order for way in self.ways if way.proof.outcome == outcome]
        found += [way for way in self.ways if way.proof.outcome != ReproOutcome.PASSED]
        return next(iter(found + self.ways), None)

    @computed_field
    @property
    def tried(self) -> list[str]:
        """Return every way in with its result, in plain words."""
        return [way.describe() for way in self.ways]

    @computed_field
    @property
    def rounds_tried(self) -> dict[str, list[str]]:
        """Return both rounds' browser results when two rounds ran before a partial failure."""
        if not self.other_round_ways:
            return {}
        other = [way.describe() for way in self.other_round_ways]
        if self.diagnosis_round == 2:
            return {"round_1": other, "round_2": self.tried}
        return {"round_1": self.tried, "round_2": other}

    @computed_field
    @property
    def repro_script_path(self) -> str | None:
        """Return the script that ran. It comes from the sandbox, never from the model."""
        return self.shown.proof.repro_script_path if self.shown else None

    @computed_field
    @property
    def guilty_files(self) -> list[str]:
        """Return the files with a confirmed quote, most likely first."""
        return list(dict.fromkeys(place.file for place in self.cause.causes)) if self.cause else []

    def _reason_without_bug(self) -> NoBugReason | None:
        if self.shown is None:
            return "nothing_was_run"
        outcome = self.shown.proof.outcome
        if outcome == ReproOutcome.PASSED:
            return "not_reproduced"
        if outcome == ReproOutcome.BOUNDARY_BLOCKED:
            return "setup_problem"
        if outcome != ReproOutcome.ASSERTION_FAILED:
            return "could_not_test"
        if self.diagnosis is None:
            return "not_judged"
        if self.diagnosis.triage_tag in SETUP_TAGS:
            return "setup_problem"
        if self.diagnosis.proof_match != ProofMatch.SAME_FAILURE:
            return "proof_does_not_match_report"
        if self.diagnosis.triage_tag not in CODE_BUG_TAGS:
            return "not_a_code_bug"
        return None

    @computed_field
    @property
    def bug_proven(self) -> bool:
        """Return True when a user can't get past a step, and that is what was reported."""
        return self._reason_without_bug() is None

    @computed_field
    @property
    def stop_reason(self) -> StopReason | None:
        """Return the first reason to stop, or None when the run may continue."""
        if self.stage_error is not None:
            return _stage_error_reason(self.stage_error.stage)
        return self._reason_without_bug() or (None if self.guilty_files else "code_not_found")

    @property
    def wrong_steps_because(self) -> str | None:
        """Return why the steps, not the page, may be wrong, or None when they are fine."""
        if self.stage_error is not None:
            return None
        if self.shown and self.shown.proof.outcome == ReproOutcome.SCRIPT_ERROR:
            return "Two elements share the name a step used."
        if self.diagnosis and self._reason_without_bug() == "proof_does_not_match_report":
            return self.diagnosis.evidence_summary
        return None

    @computed_field
    @property
    def proceed_to_stage3(self) -> bool:
        """Return True when the bug was proven and its code was found."""
        return self.stop_reason is None

    @computed_field
    @property
    def status(self) -> RunStatus:
        """Return complete, failed when a stage errored, or escalated when a human must take over."""
        if self.stage_error is not None:
            return RunStatus.FAILED
        return RunStatus.COMPLETE if self.proceed_to_stage3 else RunStatus.ESCALATED
