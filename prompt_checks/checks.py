"""100% deterministic Python contract and guardrail checks (not behavioral evals)."""

from __future__ import annotations

from typing import Any, Callable

from pydantic import BaseModel

from src.orchestrator.page_steps import CHECKS


class CheckResult(BaseModel):
    """Structured deterministic outcome for a single contract-check case."""

    passed: bool
    scores: dict[str, float]
    details: str = ""


def _build_result(scores: dict[str, float], extra_details: list[str] | None = None) -> CheckResult:
    passed = all(v == 1.0 for v in scores.values())
    failed = [k for k, v in scores.items() if v != 1.0]
    notes = list(extra_details or [])
    if failed:
        notes.append(f"Failed checks: {', '.join(failed)}")
    return CheckResult(passed=passed, scores=scores, details="; ".join(notes))


def check_extract_bug_intent(output: dict[str, Any], expected: dict[str, Any]) -> CheckResult:
    """Check Stage 1 BugIntent extraction and Gate 1 routing contract."""
    intent = output.get("intent") or {}
    scores: dict[str, float] = {
        "is_bug_report_exact": 1.0 if bool(intent.get("is_bug_report")) == bool(expected["is_bug_report"]) else 0.0,
        "status_exact": 1.0 if output.get("status") == expected["expected_status"] else 0.0,
    }
    if "expect_missing_info" in expected:
        non_empty_missing = [m for m in (intent.get("missing_info") or []) if str(m).strip()]
        scores["missing_info_match"] = (
            1.0 if bool(non_empty_missing) == bool(expected["expect_missing_info"]) else 0.0
        )
    if expected.get("require_possible_failure"):
        scores["possible_failure_present"] = (
            1.0 if bool(str(intent.get("possible_failure", "")).strip()) else 0.0
        )
    if "failing_step_known" in expected:
        unknown = str(intent.get("possible_failure", "")).lower().startswith("unknown step")
        scores["failing_step_not_guessed"] = 1.0 if unknown != bool(expected["failing_step_known"]) else 0.0
    if expected.get("expected_page_keywords"):
        page_lower = str(intent.get("page", "")).lower()
        scores["page_keyword_hit"] = (
            1.0 if any(str(kw).lower() in page_lower for kw in expected["expected_page_keywords"]) else 0.0
        )
    return _build_result(scores)


def check_classify_bug_diagnosis(output: dict[str, Any], expected: dict[str, Any]) -> CheckResult:
    """Check the judgement of a failed step, and that Gate 2 follows from it."""
    diag = output.get("diagnosis") or {}
    scores: dict[str, float] = {
        "bug_proven_exact": 1.0 if bool(output.get("bug_proven")) == bool(expected["bug_proven"]) else 0.0,
    }
    if "allowed_tags" in expected:
        scores["triage_tag_allowed"] = 1.0 if diag.get("triage_tag") in expected["allowed_tags"] else 0.0
    if "matches_report" in expected:
        matches = diag.get("proof_match") == "same_failure"
        scores["proof_match_exact"] = 1.0 if matches == bool(expected["matches_report"]) else 0.0
    if "min_confidence" in expected:
        clear = float(diag.get("confidence", 0.0)) >= float(expected["min_confidence"])
        scores["confidence_calibrated"] = 1.0 if clear else 0.0
    return _build_result(scores)


def check_plan_page_steps(output: dict[str, Any], expected: dict[str, Any]) -> CheckResult:
    """Check that the plan can run and uses and checks the elements the report is about."""
    plan = output.get("plan") or {}
    ways = plan.get("ways_in") or []
    if not expected["expect_plan"]:
        clean = not ways and bool(str(plan.get("cannot_test", "")).strip())
        return _build_result({"says_it_cannot_test": 1.0 if clean else 0.0})

    problem = output.get("problem")
    steps = [step for way in ways for step in way["steps"]] + (plan.get("then") or [])
    used = {step["name"] for step in steps}
    checked = {step["name"] for step in steps if step["action"] in {check.value for check in CHECKS}}
    scores = {
        "can_run": 1.0 if problem is None else 0.0,
        "uses_the_feature": 1.0 if set(expected["must_use"]) <= used else 0.0,
        "checks_the_result": 1.0 if set(expected.get("must_check", [])) <= checked else 0.0,
    }
    return _build_result(scores, [problem] if problem else None)


def check_investigate_codebase(output: dict[str, Any], expected: dict[str, Any]) -> CheckResult:
    """Check that the first confirmed file is the one with the mistake."""
    files = [cause["file"] for cause in output.get("causes") or []]
    return _build_result({"first_file_exact": 1.0 if files[:1] == [expected["first_file"]] else 0.0})


_CHECKERS: dict[str, Callable[[dict[str, Any], dict[str, Any]], CheckResult]] = {
    "extract_bug_intent": check_extract_bug_intent,
    "plan_page_steps": check_plan_page_steps,
    "classify_bug_diagnosis": check_classify_bug_diagnosis,
    "investigate_codebase": check_investigate_codebase,
}


def check_case(prompt_id: str, output: dict[str, Any], expected: dict[str, Any]) -> CheckResult:
    """Dispatch deterministic contract checking for a supported prompt ID."""
    checker = _CHECKERS.get(prompt_id)
    if checker is None:
        supported = ", ".join(_CHECKERS)
        raise ValueError(f"Unsupported prompt_id {prompt_id!r}; expected one of: {supported}")
    return checker(output, expected)


def make_langsmith_checkers(prompt_id: str) -> list[Any]:
    """Adapt deterministic contract checks to LangSmith's `evaluate()` SDK API."""
    if prompt_id not in _CHECKERS:
        supported = ", ".join(_CHECKERS)
        raise ValueError(f"Unsupported prompt_id {prompt_id!r}; expected one of: {supported}")

    def _run_checker(run: Any, example: Any) -> dict[str, Any]:
        if getattr(run, "error", None):
            return {"results": [{"key": "pass", "score": 0.0, "comment": str(run.error)}]}
        result = check_case(prompt_id, run.outputs or {}, example.outputs or {})
        return {
            "results": [
                {"key": "pass", "score": 1.0 if result.passed else 0.0, "comment": result.details},
                *[{"key": k, "score": v} for k, v in result.scores.items()],
            ]
        }

    return [_run_checker]
