"""100% deterministic Python contract and guardrail checks (not behavioral evals)."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Callable

from pydantic import BaseModel

from src.sandbox.script_validator import validate_repro_script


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
    if expected.get("expected_page_keywords"):
        page_lower = str(intent.get("page", "")).lower()
        scores["page_keyword_hit"] = (
            1.0 if any(str(kw).lower() in page_lower for kw in expected["expected_page_keywords"]) else 0.0
        )
    return _build_result(scores)


def check_classify_bug_diagnosis(output: dict[str, Any], expected: dict[str, Any]) -> CheckResult:
    """Check Stage 2 classification output and deterministic Gate 2B enforcement."""
    diag = output.get("diagnosis") or {}
    scores: dict[str, float] = {
        "gate_2b_proceed_exact": 1.0 if bool(output.get("proceed_to_stage3")) == bool(expected["proceed_to_stage3"]) else 0.0,
    }
    if "reproduced" in expected:
        scores["reproduced_exact"] = 1.0 if bool(diag.get("reproduced")) == bool(expected["reproduced"]) else 0.0
    if "allowed_tags" in expected:
        scores["triage_tag_allowed"] = 1.0 if diag.get("triage_tag") in expected["allowed_tags"] else 0.0
    if "matches_report" in expected:
        matches = diag.get("proof_match") == "same_failure"
        scores["proof_match_exact"] = 1.0 if matches == bool(expected["matches_report"]) else 0.0
    if "min_confidence" in expected or "max_confidence" in expected:
        confidence = float(diag.get("confidence", 0.0))
        in_bounds = True
        if "min_confidence" in expected:
            in_bounds = in_bounds and confidence >= float(expected["min_confidence"])
        if "max_confidence" in expected:
            in_bounds = in_bounds and confidence <= float(expected["max_confidence"])
        scores["confidence_calibrated"] = 1.0 if in_bounds else 0.0
    return _build_result(scores)


def check_generate_repro_script(output: dict[str, Any], expected: dict[str, Any]) -> CheckResult:
    """Check generated Playwright repro.py via AST safety rules and locator heuristics."""
    code = str(output.get("code") or "")
    scores: dict[str, float] = {}
    extra_details: list[str] = []

    if expected.get("must_pass_ast", True):
        ast_error = validate_repro_script(code)
        scores["ast_valid"] = 1.0 if ast_error is None else 0.0
        if ast_error is not None:
            extra_details.append(f"AST validation error: {ast_error}")

    if expected.get("must_use_expect", True):
        scores["uses_expect"] = 1.0 if "expect(" in code else 0.0

    if expected.get("forbid_blind_first", True):
        scores["no_blind_first"] = 1.0 if ".first" not in code else 0.0

    if expected.get("expected_tokens"):
        code_lower = code.lower()
        scores["token_hit"] = (
            1.0 if any(str(tok).lower() in code_lower for tok in expected["expected_tokens"]) else 0.0
        )

    return _build_result(scores, extra_details=extra_details)


def check_investigate_codebase(output: dict[str, Any], expected: dict[str, Any]) -> CheckResult:
    """Check codebase investigation findings and Gate 2A escalation behavior."""
    summary = output.get("summary") or {}
    expect_findings = bool(expected["expect_findings"])
    scores: dict[str, float] = {
        "gate_2a_exact": 1.0 if bool(output.get("proceed_to_reproduce")) == expect_findings else 0.0,
    }

    if expect_findings:
        findings = summary.get("findings") or {}
        guilty_files = [str(f) for f in (findings.get("guilty_files") or [])]
        normalized_files = {f.lstrip("/") for f in guilty_files} | {Path(f).name for f in guilty_files}
        expected_files = {str(f).lstrip("/") for f in expected["expected_files_any"]}
        scores["guilty_file_hit"] = 1.0 if (normalized_files & expected_files) else 0.0

        if expected.get("expected_selectors_any"):
            joined_selectors = " ".join(str(s) for s in (findings.get("selectors") or [])).lower()
            scores["selector_hit"] = (
                1.0
                if any(str(sel).lower() in joined_selectors for sel in expected["expected_selectors_any"])
                else 0.0
            )
        if "expected_route" in expected:
            scores["route_match"] = 1.0 if findings.get("route") == expected["expected_route"] else 0.0
    else:
        clean = summary.get("findings") is None and bool(str(summary.get("reason", "")).strip())
        scores["clean_escalation"] = 1.0 if clean else 0.0

    return _build_result(scores)


_CHECKERS: dict[str, Callable[[dict[str, Any], dict[str, Any]], CheckResult]] = {
    "extract_bug_intent": check_extract_bug_intent,
    "investigate_codebase": check_investigate_codebase,
    "generate_repro_script": check_generate_repro_script,
    "classify_bug_diagnosis": check_classify_bug_diagnosis,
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
