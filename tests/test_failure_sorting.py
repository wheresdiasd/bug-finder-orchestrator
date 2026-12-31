"""A missing setting or outside service must be told apart from a bug, and must never hide one."""

from __future__ import annotations

from typing import Any

import pytest

from src.orchestrator.failure_sorting import mark_setup_block
from src.sandbox.results import SetupProblem, PageEvidence, AttemptOutcome, BrowserRecord

SITE = "http://localhost:3000/"
WAITING = "Timeout. waiting for element to be visible, enabled and stable. element is not enabled"
OUTSIDE = [{"url": "https://verify.example/widget.js", "failure": "net::ERR_FAILED"}]


def _alert(text: str, visible: bool = True) -> list[dict[str, Any]]:
    return [{"role": "alert", "text": text, "visible": visible}]


def _mark(error: str = "expected to be visible", outcome: AttemptOutcome = AttemptOutcome.ASSERTION_FAILED, **page: Any) -> BrowserRecord:
    record = BrowserRecord(
        outcome=outcome, exit_code=1, error=error, repro_script_path="r.py", artifacts_dir="a", page_evidence=PageEvidence(**page)
    )
    return mark_setup_block(record, SITE)


@pytest.mark.parametrize(
    ("page", "error", "problem"),
    [
        ({"status_and_alerts": _alert("Checkout is not configured yet.")}, "x", SetupProblem.APP_TO_ENVIRONMENT),
        ({"status_and_alerts": _alert("Missing API key")}, "x", SetupProblem.APP_TO_ENVIRONMENT),
        ({"failed_requests": OUTSIDE}, WAITING, SetupProblem.APP_TO_THIRD_PARTY),
        ({"failed_requests": OUTSIDE, "status_and_alerts": _alert("Verification could not load")}, "x", SetupProblem.APP_TO_THIRD_PARTY),
        ({"status_and_alerts": _alert("Verification could not load")}, WAITING, SetupProblem.APP_TO_THIRD_PARTY),
        (
            {"network_responses": [{"url": "https://pay.example/v1", "status": 503}], "status_and_alerts": _alert("Service unavailable")},
            "x", SetupProblem.APP_TO_THIRD_PARTY,
        ),
    ],
)
def test_setup_problems_are_marked(page: dict[str, Any], error: str, problem: SetupProblem) -> None:
    marked = _mark(error, **page)
    assert (marked.outcome, marked.setup_problem) == (AttemptOutcome.SETUP_BLOCKED, problem)
    assert (marked.error or "").endswith(f"Original: {error}")


@pytest.mark.parametrize(
    ("page", "error"),
    [
        ({}, "x"),
        ({"failed_requests": OUTSIDE}, "x"),
        ({"failed_requests": OUTSIDE, "status_and_alerts": _alert("Check your inbox")}, "x"),
        ({"status_and_alerts": _alert("Not configured", visible=False)}, "x"),
        ({"failed_requests": OUTSIDE, "status_and_alerts": _alert("Could not load", visible=False)}, "x"),
        ({"network_responses": [{"url": "http://localhost:3000/api", "status": 500}]}, WAITING),
        ({"interactive_controls": [{"name": "Other", "disabled": True, "visible": True}], "failed_requests": OUTSIDE}, "x"),
    ],
)
def test_a_real_bug_is_not_hidden_by_other_things_on_the_page(page: dict[str, Any], error: str) -> None:
    assert _mark(error, **page).outcome == AttemptOutcome.ASSERTION_FAILED


def test_a_step_that_worked_stays_passed() -> None:
    assert _mark(outcome=AttemptOutcome.PASSED, status_and_alerts=_alert("not configured")).outcome == AttemptOutcome.PASSED
