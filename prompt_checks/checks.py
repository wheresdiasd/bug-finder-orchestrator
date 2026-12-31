"""100% deterministic Python contract and guardrail checks (not behavioral evals)."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import TYPE_CHECKING

from pydantic import BaseModel

from prompt_checks.datasets import (
    CodeExpected,
    NoPlanExpected,
    OpinionExpected,
    PlanExpected,
    PromptId,
    SummaryExpected,
    known_prompt,
    read_expected,
)
from src.orchestrator.page_steps import rule_for
from src.orchestrator.schemas import ReportSummary, RunStatus
from src.orchestrator.stage2_schemas import CodeQuote, FailureOpinion, CheckPlan, ProblemMatch

if TYPE_CHECKING:
    from langsmith.schemas import Example, Run

# What LangSmith takes back from a checker: one row for each score, and a comment on the "pass" row.
Feedback = dict[str, list[dict[str, str | float]]]


class CheckResult(BaseModel):
    """Structured deterministic outcome for a single contract-check case."""

    passed: bool
    scores: dict[str, float]
    details: str = ""


# The answers below are what a check reads from a stage's JSON. A check gets that JSON from LangSmith,
# not the stage's own object, so each answer is read again here, and a name that the stage no longer
# writes is an error, not a score. Every field is required for that reason, also where the stage's
# own model has a default. The field types are the stage's own, so only the top names are repeated.
class SummaryAnswer(BaseModel):
    """What a check reads from a ReadingResult."""

    summary: ReportSummary
    status: RunStatus


class PlanAnswer(BaseModel):
    """What the planner target answers: the plan, and why it can't run when it can't."""

    plan: CheckPlan
    problem: str | None


class OpinionAnswer(BaseModel):
    """What a check reads from a RunResult."""

    problem_seen: bool
    opinion: FailureOpinion | None


class CodeAnswer(BaseModel):
    """What a check reads from the code search's suspected code."""

    causes: list[CodeQuote]


def _build_result(scores: dict[str, float], extra_details: list[str] | None = None) -> CheckResult:
    passed = all(v == 1.0 for v in scores.values())
    failed = [k for k, v in scores.items() if v != 1.0]
    notes = list(extra_details or [])
    if failed:
        notes.append(f"Failed checks: {', '.join(failed)}")
    return CheckResult(passed=passed, scores=scores, details="; ".join(notes))


def check_extract_bug_intent(answer: SummaryAnswer, expected: SummaryExpected) -> CheckResult:
    """Check Stage 1 ReportSummary extraction and Gate 1 routing contract."""
    summary = answer.summary
    scores: dict[str, float] = {
        "is_bug_report_exact": 1.0 if summary.is_bug_report == expected.is_bug_report else 0.0,
        "status_exact": 1.0 if answer.status == expected.expected_status else 0.0,
    }
    if expected.expect_missing_info is not None:
        non_empty_missing = [m for m in summary.missing_info if m.strip()]
        scores["missing_info_match"] = 1.0 if bool(non_empty_missing) == expected.expect_missing_info else 0.0
    if expected.require_possible_failure:
        scores["possible_failure_present"] = 1.0 if summary.possible_failure.strip() else 0.0
    if expected.failing_step_known is not None:
        unknown = summary.possible_failure.lower().startswith("unknown step")
        scores["failing_step_not_guessed"] = 1.0 if unknown != expected.failing_step_known else 0.0
    if expected.expected_page_keywords:
        page_lower = summary.page.lower()
        scores["page_keyword_hit"] = (
            1.0 if any(kw.lower() in page_lower for kw in expected.expected_page_keywords) else 0.0
        )
    return _build_result(scores)


def check_classify_bug_diagnosis(answer: OpinionAnswer, expected: OpinionExpected) -> CheckResult:
    """Check the opinion on a failed step, and that Gate 2 follows from it."""
    opinion = answer.opinion
    scores: dict[str, float] = {
        "problem_seen_exact": 1.0 if answer.problem_seen == expected.problem_seen else 0.0,
    }
    # A step that was never judged has no tag, does not match the report, and has no confidence.
    if expected.allowed_tags is not None:
        allowed = opinion is not None and opinion.triage_tag in expected.allowed_tags
        scores["triage_tag_allowed"] = 1.0 if allowed else 0.0
    if expected.matches_report is not None:
        matches = opinion is not None and opinion.problem_match == ProblemMatch.SAME_PROBLEM
        scores["problem_match_exact"] = 1.0 if matches == expected.matches_report else 0.0
    if expected.min_confidence is not None:
        clear = (opinion.confidence if opinion is not None else 0.0) >= expected.min_confidence
        scores["confidence_calibrated"] = 1.0 if clear else 0.0
    return _build_result(scores)


def check_plan_page_steps(answer: PlanAnswer, expected: PlanExpected | NoPlanExpected) -> CheckResult:
    """Check that the plan can run and uses and checks the elements the report is about."""
    plan = answer.plan
    if isinstance(expected, NoPlanExpected):
        clean = not plan.ways_in and bool(plan.cannot_test.strip())
        return _build_result({"says_it_cannot_test": 1.0 if clean else 0.0})

    steps = [step for way in plan.ways_in for step in way.steps] + plan.then
    used = {step.name for step in steps}
    checked = {step.name for step in steps if rule_for(step.action).is_check}
    scores = {
        "can_run": 1.0 if answer.problem is None else 0.0,
        "uses_the_feature": 1.0 if set(expected.must_use) <= used else 0.0,
        "checks_the_result": 1.0 if set(expected.must_check) <= checked else 0.0,
    }
    return _build_result(scores, [answer.problem] if answer.problem else None)


def check_investigate_codebase(answer: CodeAnswer, expected: CodeExpected) -> CheckResult:
    """Check that the first suspected file is the one with the mistake."""
    files = [cause.file for cause in answer.causes]
    return _build_result({"first_file_exact": 1.0 if files[:1] == [expected.first_file] else 0.0})


def check_case(prompt_id: PromptId, output: Mapping[str, object], expected: Mapping[str, object]) -> CheckResult:
    """Read a target's JSON answer and a case's expected answer, and score one against the other.

    Raises ValidationError when either does not fit the prompt. A name that this check does not read is allowed,
    because an example saved in LangSmith long ago may still hold one.
    """
    wanted = read_expected(prompt_id, expected)
    match wanted:
        case SummaryExpected():
            return check_extract_bug_intent(SummaryAnswer.model_validate(output), wanted)
        case PlanExpected() | NoPlanExpected():
            return check_plan_page_steps(PlanAnswer.model_validate(output), wanted)
        case OpinionExpected():
            return check_classify_bug_diagnosis(OpinionAnswer.model_validate(output), wanted)
        case CodeExpected():
            return check_investigate_codebase(CodeAnswer.model_validate(output), wanted)


def make_langsmith_checkers(prompt_id: PromptId) -> list[Callable[[Run, Example], Feedback]]:
    """Adapt deterministic contract checks to LangSmith's `evaluate()` SDK API."""
    known_prompt(prompt_id)

    def _run_checker(run: Run, example: Example) -> Feedback:
        if run.error:
            return {"results": [{"key": "pass", "score": 0.0, "comment": run.error}]}
        result = check_case(prompt_id, run.outputs or {}, example.outputs or {})
        scores: list[dict[str, str | float]] = [{"key": k, "score": v} for k, v in result.scores.items()]
        return {
            "results": [
                {"key": "pass", "score": 1.0 if result.passed else 0.0, "comment": result.details},
                *scores,
            ]
        }

    return [_run_checker]
