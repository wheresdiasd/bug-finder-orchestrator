"""The gates: the only place that decides whether a run may move to the next stage.

Each result calculates its decision from the evidence it holds. Nobody can pass a decision in,
so a result can never say "stop" and "continue" at the same time.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, SerializerFunctionWrapHandler, computed_field, model_serializer

from src.orchestrator.schemas import ReportSummary, RunStatus, StageName
from src.orchestrator.stage2_schemas import Attempt, FailureOpinion, ProblemMatch, QuoteCheckedCode, StageFailure, TriageTag
from src.sandbox.results import AttemptOutcome

NoBugReason = Literal[
    "nothing_was_run",
    "problem_not_seen",
    "setup_problem",
    "could_not_test",
    "not_judged",
    "different_problem",
    "not_a_code_bug",
]
StopReason = Literal[
    NoBugReason,
    "code_not_found",
    "extract_intent_failed",
    "code_search_failed",
    "reproduce_failed",
    "classify_failed",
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


def _what_to_fix(tag: TriageTag) -> Literal["code", "setup", "neither"]:
    # mypy reports a missing return here when a new tag has no answer.
    match tag:
        case TriageTag.UI_FUNCTIONAL | TriageTag.DATA_STATE:
            return "code"
        case TriageTag.CONFIG_ENV | TriageTag.INFRA_DEPENDENCY:
            # A missing server, setting or outside service needs a person to fix the setup, not the code.
            return "setup"
        case TriageTag.OTHER:
            return "neither"


class _GateResult(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class ReadingResult(_GateResult):
    """Gate 1: only real bug reports go on to Stage 2."""

    summary: ReportSummary

    @computed_field
    @property
    def proceed_to_stage2(self) -> bool:
        """Return True when the report describes a bug."""
        return self.summary.is_bug_report

    @computed_field
    @property
    def status(self) -> RunStatus:
        """Return not_a_bug, details_missing when details are missing, or complete."""
        if not self.proceed_to_stage2:
            return RunStatus.NOT_A_BUG
        has_missing = any(item.strip() for item in self.summary.missing_info)
        return RunStatus.DETAILS_MISSING if has_missing else RunStatus.COMPLETE


class RunResult(_GateResult):
    """Gate 2: a complete run needs a failed step that matches the bug report, a code-bug opinion, and a quoted line of code.

    `ways` is what our own sandbox recorded. `opinion` is what the model thinks. `suspected_code` is the model's
    answer after every quote in it was checked against the files. `stage_error` records a recoverable
    later-stage failure so earlier evidence is kept without looking like a full success.
    """

    ways: list[Attempt] = Field(default_factory=list, exclude=True, repr=False)
    other_round_ways: list[Attempt] = Field(default_factory=list, exclude=True, repr=False)
    opinion: FailureOpinion | None = None
    opinion_round: int | None = None
    suspected_code: QuoteCheckedCode | None = None
    not_tested_because: str = ""
    stage_error: StageFailure | None = None

    @model_serializer(mode="wrap")
    def _serialize(self, handler: SerializerFunctionWrapHandler) -> dict[str, object]:
        # Only keys are removed here. The values are whatever pydantic wrote, and are never read.
        data: dict[str, object] = handler(self)
        if self.stage_error is None:
            data.pop("stage_error", None)
            data.pop("rounds_tried", None)
            data.pop("opinion_round", None)
        else:
            if not self.other_round_ways:
                data.pop("rounds_tried", None)
            if self.opinion_round is None:
                data.pop("opinion_round", None)
        return data

    # A copy with a changed field is only made through the methods below. See BrowserRecord.
    def with_other_round(self, ways: list[Attempt]) -> RunResult:
        """Return this result with the other round's browser results kept beside it."""
        return self.model_copy(update={"other_round_ways": ways})

    def judged_in_round(self, round_num: int) -> RunResult:
        """Return this result with the round its opinion belongs to."""
        return self.model_copy(update={"opinion_round": round_num})

    def with_suspected_code(self, code: QuoteCheckedCode) -> RunResult:
        """Return this result with the code suspected of causing the failure."""
        return self.model_copy(update={"suspected_code": code})

    def not_tested(self, because: str) -> RunResult:
        """Return this result with the reason a later round could not test the page."""
        return self.model_copy(update={"not_tested_because": because})

    def stopped_by(self, failure: StageFailure, other_round_ways: list[Attempt]) -> RunResult:
        """Return this result with the stage failure that ended the run."""
        return self.model_copy(update={"other_round_ways": other_round_ways, "stage_error": failure})

    @property
    def shown(self) -> Attempt | None:
        """Return the result that decides the run: a failed step first, then a setup problem."""
        order = (AttemptOutcome.ASSERTION_FAILED, AttemptOutcome.SETUP_BLOCKED)
        found = [way for outcome in order for way in self.ways if way.record.outcome == outcome]
        found += [way for way in self.ways if way.record.outcome != AttemptOutcome.PASSED]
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
        if self.opinion_round == 2:
            return {"round_1": other, "round_2": self.tried}
        return {"round_1": self.tried, "round_2": other}

    @computed_field
    @property
    def repro_script_path(self) -> str | None:
        """Return the script that ran. It comes from the sandbox, never from the model."""
        return self.shown.record.repro_script_path if self.shown else None

    @computed_field
    @property
    def suspected_files(self) -> list[str]:
        """Return the files with a checked quote, most likely first."""
        return list(dict.fromkeys(place.file for place in self.suspected_code.causes)) if self.suspected_code else []

    def _reason_without_bug(self) -> NoBugReason | None:
        if self.shown is None:
            return "nothing_was_run"
        outcome = self.shown.record.outcome
        if outcome == AttemptOutcome.PASSED:
            return "problem_not_seen"
        if outcome == AttemptOutcome.SETUP_BLOCKED:
            return "setup_problem"
        if outcome != AttemptOutcome.ASSERTION_FAILED:
            return "could_not_test"
        if self.opinion is None:
            return "not_judged"
        if _what_to_fix(self.opinion.triage_tag) == "setup":
            return "setup_problem"
        if self.opinion.problem_match != ProblemMatch.SAME_PROBLEM:
            return "different_problem"
        if _what_to_fix(self.opinion.triage_tag) != "code":
            return "not_a_code_bug"
        return None

    @computed_field
    @property
    def problem_seen(self) -> bool:
        """Return True when a step failed and the AI says that it is the reported bug. This is not proof."""
        return self._reason_without_bug() is None

    @computed_field
    @property
    def stop_reason(self) -> StopReason | None:
        """Return the first reason to stop, or None when the run may continue."""
        if self.stage_error is not None:
            return _stage_error_reason(self.stage_error.stage)
        return self._reason_without_bug() or (None if self.suspected_files else "code_not_found")

    @property
    def wrong_steps_because(self) -> str | None:
        """Return why the steps, not the page, may be wrong, or None when they are fine."""
        if self.stage_error is not None:
            return None
        if self.shown and self.shown.record.outcome == AttemptOutcome.SCRIPT_ERROR:
            return "Two elements share the name a step used."
        if self.opinion and self._reason_without_bug() == "different_problem":
            return self.opinion.evidence_summary
        return None

    @computed_field
    @property
    def status(self) -> RunStatus:
        """Return complete, failed when a stage errored, or needs_a_person when a human must take over."""
        if self.stage_error is not None:
            return RunStatus.FAILED
        return RunStatus.COMPLETE if self.stop_reason is None else RunStatus.NEEDS_A_PERSON
