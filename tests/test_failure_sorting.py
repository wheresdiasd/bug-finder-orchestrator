"""Unit tests for deterministic failure sorting, boundary detection, and Gate 2B clamping."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import BaseMessage
from langchain_core.outputs import ChatGeneration, ChatResult

from src.orchestrator.classify import run_classify
from src.orchestrator.failure_sorting import (
    detect_boundary_block,
    normalize_error_signature,
    sort_attempt_failure,
)
from src.orchestrator.schemas import BugIntent, BugReportInput, RunStatus
from src.orchestrator.stage2_schemas import (
    DiagnosticReport,
    InvestigationFindings,
    InvestigationSummary,
    TriageTag,
)
from src.orchestrator.state import create_initial_state
from src.sandbox.results import BoundaryType, PageEvidence, ReproOutcome, ReproProof


class _FakeClassifyModel(BaseChatModel):
    diagnosis: DiagnosticReport

    def _generate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: Any = None,
        **kwargs: Any,
    ) -> ChatResult:
        return ChatResult(generations=[ChatGeneration(message=messages[0])])

    def with_structured_output(self, schema: type[Any], **kwargs: Any) -> Any:
        diagnosis = self.diagnosis

        class _Structured:
            def invoke(self, messages: list[Any]) -> Any:
                return diagnosis

        return _Structured()

    @property
    def _llm_type(self) -> str:
        return "fake-classify"


def _investigation() -> InvestigationSummary:
    return InvestigationSummary(
        findings=InvestigationFindings(
            guilty_files=["src/form.tsx"],
            route="/",
            selectors=["#submit-btn", "#status"],
            repro_hypothesis="Submit form and verify status message.",
        ),
        reason="Located form handler.",
    )


def _proof(
    tmp_path: Path,
    outcome: ReproOutcome = ReproOutcome.ASSERTION_FAILED,
    exit_code: int = 1,
    *,
    error: str | None = "AssertionError: failed",
    failing_line: int | None = None,
    page_evidence: PageEvidence | None = None,
    blocking_boundary: BoundaryType | None = None,
) -> ReproProof:
    return ReproProof(
        outcome=outcome,
        exit_code=exit_code,
        error=error,
        repro_script_path=str(tmp_path / "repro.py"),
        artifacts_dir=str(tmp_path / "artifacts"),
        failing_line=failing_line,
        page_evidence=page_evidence,
        blocking_boundary=blocking_boundary,
    )


def test_normalize_error_signature_collapses_transient_tokens() -> None:
    err_a = (
        "Timeout 10000ms exceeded at http://localhost:3001/signup "
        "in /home/dev/run_1/attempt_1/repro.py line 14 "
        "req 123e4567-e89b-12d3-a456-426614174000\n   waiting for #btn"
    )
    err_b = (
        "Timeout 15000ms exceeded at http://localhost:4173/signup "
        "in /work/attempt_2/repro.py line 29 "
        "req 98765432-e89b-12d3-a456-426614174999 waiting for #btn"
    )
    assert normalize_error_signature(err_a) == normalize_error_signature(err_b)
    assert normalize_error_signature(None) == ""
    assert normalize_error_signature("") == ""


def test_precondition_assertion_downgrades_to_script_error_without_boundary(tmp_path: Path) -> None:
    code = (
        "from playwright.sync_api import expect\n"
        "def repro(page, target_url):\n"
        "    page.goto(target_url)\n"
        "    expect(page.locator('#submit-btn')).to_be_enabled()\n"
        "    page.locator('#submit-btn').click()\n"
    )
    proof = _proof(
        tmp_path,
        outcome=ReproOutcome.ASSERTION_FAILED,
        exit_code=1,
        error="Locator expected to be enabled",
        failing_line=4,
    )
    sorted_proof = sort_attempt_failure(proof, code, "http://localhost:3000/", _investigation())
    assert sorted_proof.outcome == ReproOutcome.SCRIPT_ERROR
    assert "precondition" in (sorted_proof.error or "").lower()
    assert "does not count as bug reproduction" in (sorted_proof.error or "").lower()


def test_precondition_assertion_with_cross_origin_failure_and_aria_disabled_is_third_party_block(
    tmp_path: Path,
) -> None:
    code = (
        "from playwright.sync_api import expect\n"
        "def repro(page, target_url):\n"
        "    page.goto(target_url)\n"
        "    expect(page.locator('#submit-btn')).to_be_enabled()\n"
        "    page.locator('#submit-btn').click()\n"
    )
    evidence = PageEvidence(
        page_url="http://localhost:3000/form",
        interactive_controls=[{"tag": "button", "name": "Submit", "disabled": False, "aria_disabled": "true"}],
        failed_requests=[
            {"url": "https://cdn.external-verify.example/widget.js", "method": "GET", "failure": "net::ERR_FAILED"}
        ],
    )
    proof = _proof(
        tmp_path,
        outcome=ReproOutcome.ASSERTION_FAILED,
        exit_code=1,
        error="Locator expected to be enabled",
        failing_line=4,
        page_evidence=evidence,
    )
    sorted_proof = sort_attempt_failure(proof, code, "http://localhost:3000/", _investigation())
    assert sorted_proof.outcome == ReproOutcome.BOUNDARY_BLOCKED
    assert sorted_proof.blocking_boundary == BoundaryType.APP_TO_THIRD_PARTY
    assert "app_to_third_party" in (sorted_proof.error or "")


def test_not_configured_alert_detects_environment_boundary_block(tmp_path: Path) -> None:
    evidence = PageEvidence(
        page_url="http://localhost:3000/",
        status_and_alerts=[
            {"role": "alert", "text": "Service is not configured in this environment.", "visible": True}
        ],
    )
    proof = _proof(
        tmp_path,
        outcome=ReproOutcome.SCRIPT_ERROR,
        exit_code=2,
        error="Submit button timed out",
        page_evidence=evidence,
    )
    boundary, reason = detect_boundary_block(proof, "http://localhost:3000/", _investigation())
    assert boundary == BoundaryType.APP_TO_ENVIRONMENT
    assert reason is not None and "not configured" in reason.lower()

    sorted_proof = sort_attempt_failure(proof, "def repro(page, target_url): pass\n", "http://localhost:3000/", _investigation())
    assert sorted_proof.outcome == ReproOutcome.BOUNDARY_BLOCKED
    assert sorted_proof.blocking_boundary == BoundaryType.APP_TO_ENVIRONMENT


def test_hidden_alert_and_hidden_disabled_control_do_not_trigger_boundary_block(tmp_path: Path) -> None:
    code = (
        "from playwright.sync_api import expect\n"
        "def repro(page, target_url):\n"
        "    page.goto(target_url)\n"
        "    expect(page.get_by_role('dialog', name='Join')).to_be_visible()\n"
        "    page.get_by_role('button', name='Open').click()\n"
    )
    evidence = PageEvidence(
        page_url="http://localhost:3000/",
        interactive_controls=[
            {"tag": "button", "name": "Submit", "disabled": False, "aria_disabled": "true", "visible": False}
        ],
        status_and_alerts=[
            {"role": "alert", "text": "Service is not configured yet.", "visible": False}
        ],
        failed_requests=[
            {"url": "https://cdn.external-verify.example/widget.js", "method": "GET", "failure": "net::ERR_FAILED"}
        ],
    )
    proof = _proof(
        tmp_path,
        outcome=ReproOutcome.ASSERTION_FAILED,
        exit_code=1,
        error="Locator expected to be visible",
        failing_line=4,
        page_evidence=evidence,
    )
    boundary, reason = detect_boundary_block(proof, "http://localhost:3000/", _investigation())
    assert boundary is None and reason is None

    sorted_proof = sort_attempt_failure(proof, code, "http://localhost:3000/", _investigation())
    assert sorted_proof.outcome == ReproOutcome.SCRIPT_ERROR
    assert sorted_proof.blocking_boundary is None


def test_visible_aria_disabled_button_with_cross_origin_failure_is_third_party_block(
    tmp_path: Path,
) -> None:
    evidence = PageEvidence(
        page_url="http://localhost:3000/form",
        interactive_controls=[
            {"tag": "button", "name": "Submit", "disabled": False, "aria_disabled": "true", "visible": True}
        ],
        failed_requests=[
            {"url": "https://cdn.external-verify.example/widget.js", "method": "GET", "failure": "net::ERR_FAILED"}
        ],
    )
    proof = _proof(
        tmp_path,
        outcome=ReproOutcome.SCRIPT_ERROR,
        exit_code=2,
        error="Button remained disabled",
        page_evidence=evidence,
    )
    boundary, reason = detect_boundary_block(proof, "http://localhost:3000/", _investigation())
    assert boundary == BoundaryType.APP_TO_THIRD_PARTY
    assert reason is not None and "cross-origin" in reason.lower()

    sorted_proof = sort_attempt_failure(proof, "def repro(page, target_url): pass\n", "http://localhost:3000/", _investigation())
    assert sorted_proof.outcome == ReproOutcome.BOUNDARY_BLOCKED
    assert sorted_proof.blocking_boundary == BoundaryType.APP_TO_THIRD_PARTY


def test_same_origin_500_after_click_stays_assertion_failed(tmp_path: Path) -> None:
    code = (
        "from playwright.sync_api import expect\n"
        "def repro(page, target_url):\n"
        "    page.goto(target_url)\n"
        "    page.locator('#submit-btn').click()\n"
        "    expect(page.locator('#status')).to_have_text('Saved')\n"
    )
    evidence = PageEvidence(
        page_url="http://localhost:3000/",
        network_responses=[
            {"url": "http://localhost:3000/api/submit", "method": "POST", "status": 500, "body_snippet": "Internal error"}
        ],
    )
    proof = _proof(
        tmp_path,
        outcome=ReproOutcome.ASSERTION_FAILED,
        exit_code=1,
        error="Expected 'Saved', got 'Error'",
        failing_line=5,
        page_evidence=evidence,
    )
    boundary, reason = detect_boundary_block(proof, "http://localhost:3000/", _investigation())
    assert boundary is None and reason is None

    sorted_proof = sort_attempt_failure(proof, code, "http://localhost:3000/", _investigation())
    assert sorted_proof.outcome == ReproOutcome.ASSERTION_FAILED
    assert sorted_proof.blocking_boundary is None


def test_non_precondition_assertion_with_visible_env_alert_is_environment_block(tmp_path: Path) -> None:
    code = (
        "from playwright.sync_api import expect\n"
        "def repro(page, target_url):\n"
        "    page.goto(target_url)\n"
        "    page.locator('#submit-btn').click()\n"
        "    expect(page.get_by_text('Saved')).to_be_visible()\n"
    )
    evidence = PageEvidence(
        page_url="http://localhost:3000/",
        status_and_alerts=[
            {"role": "alert", "text": "API key not configured", "visible": True}
        ],
    )
    proof = _proof(
        tmp_path,
        outcome=ReproOutcome.ASSERTION_FAILED,
        exit_code=1,
        error="Locator expected to be visible: get_by_text('Saved')",
        failing_line=5,
        page_evidence=evidence,
    )
    sorted_proof = sort_attempt_failure(proof, code, "http://localhost:3000/", _investigation())
    assert sorted_proof.outcome == ReproOutcome.BOUNDARY_BLOCKED
    assert sorted_proof.blocking_boundary == BoundaryType.APP_TO_ENVIRONMENT
    assert "app_to_environment" in (sorted_proof.error or "")


def test_non_precondition_assertion_with_visible_third_party_block_is_third_party_block(
    tmp_path: Path,
) -> None:
    code = (
        "from playwright.sync_api import expect\n"
        "def repro(page, target_url):\n"
        "    page.goto(target_url)\n"
        "    page.locator('#submit-btn').click()\n"
        "    expect(page.get_by_text('Saved')).to_be_visible()\n"
    )
    evidence = PageEvidence(
        page_url="http://localhost:3000/",
        interactive_controls=[
            {"tag": "button", "name": "Submit", "disabled": True, "visible": True}
        ],
        status_and_alerts=[
            {"role": "alert", "text": "External service unavailable", "visible": True}
        ],
        failed_requests=[
            {"url": "https://cdn.external-verify.example/widget.js", "method": "GET", "failure": "net::ERR_FAILED"}
        ],
    )
    proof = _proof(
        tmp_path,
        outcome=ReproOutcome.ASSERTION_FAILED,
        exit_code=1,
        error="Locator expected to be visible: get_by_text('Saved')",
        failing_line=5,
        page_evidence=evidence,
    )
    sorted_proof = sort_attempt_failure(proof, code, "http://localhost:3000/", _investigation())
    assert sorted_proof.outcome == ReproOutcome.BOUNDARY_BLOCKED
    assert sorted_proof.blocking_boundary == BoundaryType.APP_TO_THIRD_PARTY
    assert "app_to_third_party" in (sorted_proof.error or "")


def test_non_precondition_assertion_with_hidden_boundary_alerts_stays_assertion_failed(
    tmp_path: Path,
) -> None:
    code = (
        "from playwright.sync_api import expect\n"
        "def repro(page, target_url):\n"
        "    page.goto(target_url)\n"
        "    page.locator('#submit-btn').click()\n"
        "    expect(page.get_by_text('Saved')).to_be_visible()\n"
    )
    evidence = PageEvidence(
        page_url="http://localhost:3000/",
        interactive_controls=[
            {"tag": "button", "name": "Submit", "disabled": True, "visible": False}
        ],
        status_and_alerts=[
            {"role": "alert", "text": "API key not configured", "visible": False},
            {"role": "alert", "text": "External service unavailable", "visible": False},
        ],
        failed_requests=[
            {"url": "https://cdn.external-verify.example/widget.js", "method": "GET", "failure": "net::ERR_FAILED"}
        ],
    )
    proof = _proof(
        tmp_path,
        outcome=ReproOutcome.ASSERTION_FAILED,
        exit_code=1,
        error="Locator expected to be visible: get_by_text('Saved')",
        failing_line=5,
        page_evidence=evidence,
    )
    sorted_proof = sort_attempt_failure(proof, code, "http://localhost:3000/", _investigation())
    assert sorted_proof.outcome == ReproOutcome.ASSERTION_FAILED
    assert sorted_proof.blocking_boundary is None


def test_non_precondition_assertion_without_boundary_block_stays_assertion_failed(
    tmp_path: Path,
) -> None:
    code = (
        "from playwright.sync_api import expect\n"
        "def repro(page, target_url):\n"
        "    page.goto(target_url)\n"
        "    page.locator('#submit-btn').click()\n"
        "    expect(page.get_by_text('Saved')).to_be_visible()\n"
    )
    evidence = PageEvidence(
        page_url="http://localhost:3000/",
        status_and_alerts=[
            {"role": "alert", "text": "Could not save form", "visible": True}
        ],
    )
    proof = _proof(
        tmp_path,
        outcome=ReproOutcome.ASSERTION_FAILED,
        exit_code=1,
        error="Locator expected to be visible: get_by_text('Saved')",
        failing_line=5,
        page_evidence=evidence,
    )
    sorted_proof = sort_attempt_failure(proof, code, "http://localhost:3000/", _investigation())
    assert sorted_proof.outcome == ReproOutcome.ASSERTION_FAILED
    assert sorted_proof.blocking_boundary is None


@pytest.mark.parametrize(
    ("blocking_boundary", "initial_tag", "expected_tag"),
    [
        (BoundaryType.APP_TO_THIRD_PARTY, TriageTag.UI_FUNCTIONAL, TriageTag.INFRA_DEPENDENCY),
        (BoundaryType.APP_TO_ENVIRONMENT, TriageTag.DATA_STATE, TriageTag.CONFIG_ENV),
        (None, TriageTag.UI_FUNCTIONAL, TriageTag.CONFIG_ENV),
        (None, TriageTag.INFRA_DEPENDENCY, TriageTag.INFRA_DEPENDENCY),
    ],
)
def test_gate_2b_clamps_boundary_blocked_outcomes(
    tmp_path: Path,
    blocking_boundary: BoundaryType | None,
    initial_tag: TriageTag,
    expected_tag: TriageTag,
) -> None:
    state = create_initial_state(BugReportInput(text="Submit blocked"), run_id="run-gate2b")
    state["intent"] = BugIntent(
        page="/",
        expected_behavior="Submits cleanly",
        actual_behavior="Blocked",
        possible_failure="External or config block",
        missing_info=[],
    )
    state["scratchpad"]["investigation"] = _investigation().model_dump(mode="json")
    state["scratchpad"]["repro_proof"] = _proof(
        tmp_path,
        outcome=ReproOutcome.BOUNDARY_BLOCKED,
        exit_code=4,
        error="Boundary block",
        blocking_boundary=blocking_boundary,
    ).model_dump(mode="json")

    model = _FakeClassifyModel(
        diagnosis=DiagnosticReport(
            proof_match="same_failure",
            reproduced=True,
            triage_tag=initial_tag,
            confidence=0.95,
            guilty_files=["src/form.tsx"],
            evidence_summary="Hallucinated reproduction.",
        )
    )
    result = run_classify(state, model=model)
    assert result.diagnosis.reproduced is False
    assert result.proceed_to_stage3 is False
    assert result.status == RunStatus.ESCALATED
    assert result.diagnosis.triage_tag == expected_tag


@pytest.mark.parametrize(
    "evidence",
    [
        {"alerts": ["Verification complete."]},
        {"alerts": ["Verification email sent"]},
        {"alerts": ["API key copied"]},
        {"alerts": [], "failed": "https://analytics.example/a.js"},
    ],
)
def test_reproduced_bug_is_not_hidden_by_unrelated_page_state(tmp_path: Path, evidence: dict[str, Any]) -> None:
    """Success messages, blocked analytics and unrelated disabled buttons must not hide a real bug."""
    code = (
        "from playwright.sync_api import expect\n"
        "def repro(page, target_url):\n"
        "    page.get_by_role('button', name='Join').click()\n"
        "    expect(page.get_by_text('Check your inbox')).to_be_visible()\n"
    )
    failed = [{"url": evidence["failed"]}] if "failed" in evidence else []
    page = PageEvidence(
        interactive_controls=[{"tag": "button", "name": "Still illustration", "disabled": True, "visible": True}],
        status_and_alerts=[{"text": text, "visible": True} for text in evidence["alerts"]],
        failed_requests=failed,
    )
    proof = _proof(tmp_path, failing_line=4, page_evidence=page)
    result = sort_attempt_failure(proof, code, "http://localhost:3000/", _investigation())
    assert result.outcome == ReproOutcome.ASSERTION_FAILED


def test_blocked_control_used_by_the_script_is_still_a_boundary_block(tmp_path: Path) -> None:
    code = (
        "def repro(page, target_url):\n"
        "    page.get_by_role('button', name='Join').click()\n"
        "    expect(page.get_by_text('Done')).to_be_visible()\n"
    )
    page = PageEvidence(
        interactive_controls=[{"tag": "button", "name": "Join", "aria_disabled": "true", "visible": True}],
        failed_requests=[{"url": "https://verify.example/widget.js"}],
    )
    proof = _proof(tmp_path, failing_line=3, page_evidence=page)
    result = sort_attempt_failure(proof, code, "http://localhost:3000/", _investigation())
    assert result.outcome == ReproOutcome.BOUNDARY_BLOCKED
