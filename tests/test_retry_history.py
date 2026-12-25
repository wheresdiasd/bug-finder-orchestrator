"""Unit tests for Stage 2 retry history, reflection loop, repeat guard, and model fallback."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import BaseMessage
from langchain_core.outputs import ChatGeneration, ChatResult

from src.orchestrator.models import get_stronger_repro_model
from src.orchestrator.repro_exec import execute_repro_with_retries
from src.orchestrator.reproduce import run_reproduce
from src.orchestrator.schemas import BugIntent, BugReportInput
from src.orchestrator.stage2_prompts import (
    _format_page_evidence,
    _format_retry_history,
    REPO_PATH_NOTE,
    build_investigate_user_message,
    build_reflect_failure_messages,
)
from src.orchestrator.stage2_schemas import (
    AttemptReflection,
    BoundaryCrossing,
    InvestigationFindings,
    InvestigationSummary,
    ReproScript,
    RetryAttemptRecord,
)
from src.orchestrator.state import create_initial_state
from src.sandbox.results import BoundaryType, PageEvidence, ReproOutcome, ReproProof
from src.sandbox.script_validator import InvalidScriptError

VALID_SCRIPT = (
    "from playwright.sync_api import expect\n"
    "def repro(page, target_url: str) -> None:\n"
    "    page.goto(target_url)\n"
    "    page.locator('#submit-btn').click()\n"
    "    expect(page.locator('#result')).to_be_visible()\n"
)

INVALID_AST_SCRIPT = "import os\ndef repro(page, target_url):\n    while True:\n        pass\n"


class _FakeLoopModel(BaseChatModel):
    label: str = "primary"
    structured_outputs: dict[type[Any], list[Any]] = {}
    calls: list[tuple[str, str, list[Any]]] = []

    def _generate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: Any = None,
        **kwargs: Any,
    ) -> ChatResult:
        return ChatResult(generations=[ChatGeneration(message=messages[0])])

    def with_structured_output(self, schema: type[Any], **kwargs: Any) -> Any:
        label = self.label
        outputs = self.structured_outputs[schema]
        calls = self.calls

        class _Structured:
            def invoke(self, messages: list[Any]) -> Any:
                calls.append((label, schema.__name__, messages))
                return outputs.pop(0)

        return _Structured()

    @property
    def _llm_type(self) -> str:
        return f"fake-{self.label}"


def _make_state() -> tuple[dict[str, Any], BugIntent, InvestigationSummary]:
    intent = BugIntent(
        page="/",
        expected_behavior="Shows confirmation message",
        actual_behavior="Fails to submit",
        possible_failure="Missing handler or external block",
        missing_info=[],
    )
    investigation = InvestigationSummary(
        findings=InvestigationFindings(
            guilty_files=["src/form.tsx"],
            route="/",
            selectors=["#submit-btn", "#result"],
            boundaries_crossed=[
                BoundaryCrossing(
                    boundary=BoundaryType.APP_TO_THIRD_PARTY,
                    component="external-verifier",
                    blocking_signal="verification widget unavailable",
                )
            ],
            repro_hypothesis="Click #submit-btn and verify #result.",
        ),
        reason="Found form handler.",
    )
    state = create_initial_state(BugReportInput(text="Form submit fails"), run_id="run-hist")
    state["intent"] = intent
    state["scratchpad"]["investigation"] = investigation.model_dump(mode="json")
    return state, intent, investigation


def _make_proof(
    attempt_dir: Path,
    outcome: ReproOutcome,
    exit_code: int,
    *,
    error: str | None = None,
    page_evidence: PageEvidence | None = None,
) -> ReproProof:
    artifacts = attempt_dir / "artifacts"
    artifacts.mkdir(parents=True, exist_ok=True)
    script = attempt_dir / "repro.py"
    script.write_text(VALID_SCRIPT, encoding="utf-8")
    return ReproProof(
        outcome=outcome,
        exit_code=exit_code,
        error=error,
        repro_script_path=str(script),
        artifacts_dir=str(artifacts),
        page_evidence=page_evidence,
    )


def test_retry_history_persisted_and_reflection_fed_to_next_prompt(tmp_path: Path) -> None:
    state, _, _ = _make_state()
    calls: list[tuple[str, str, list[Any]]] = []
    model = _FakeLoopModel(
        label="primary",
        calls=calls,
        structured_outputs={
            ReproScript: [
                ReproScript(summary="Bad AST attempt", code=INVALID_AST_SCRIPT),
                ReproScript(summary="Runtime error attempt", code=VALID_SCRIPT),
                ReproScript(summary="Fixed attempt", code=VALID_SCRIPT),
            ],
            AttemptReflection: [
                AttemptReflection(
                    what_failed="Button click timed out",
                    likely_cause="Selector #submit-btn matched wrong node",
                    stopped_at_boundary="script_bug",
                    is_boundary_block=False,
                    recommended_change="Target role=button name='Submit'",
                )
            ],
        },
    )

    run_count = 0

    def _runner(target_url: str, attempt_dir: Path, repro_code: str) -> ReproProof:
        nonlocal run_count
        run_count += 1
        if run_count == 1:
            return _make_proof(attempt_dir, ReproOutcome.SCRIPT_ERROR, 2, error="Timeout 10000ms waiting for #submit-btn")
        return _make_proof(attempt_dir, ReproOutcome.ASSERTION_FAILED, 1, error="Expected confirmation")

    proof = run_reproduce(state, "http://localhost:3000/", tmp_path / "art", model=model, runner_fn=_runner)
    assert proof.outcome == ReproOutcome.ASSERTION_FAILED
    assert proof.attempt == 3

    # History persisted to both state["repro_history"] and state["scratchpad"]["repro_history"]
    assert len(state["repro_history"]) == 3
    assert state["repro_history"] == state["scratchpad"]["repro_history"]
    assert state["repro_history"][0]["reflection"] is None  # Static AST error skipped reflection
    assert state["repro_history"][1]["reflection"]["recommended_change"] == "Target role=button name='Submit'"

    # Only one reflection call ran (skipped attempt 1 AST error)
    reflection_calls = [c for c in model.calls if c[1] == "AttemptReflection"]
    assert len(reflection_calls) == 1

    # Third ReproScript prompt received both retry_history and Latest AttemptReflection
    script_calls = [c for c in model.calls if c[1] == "ReproScript"]
    third_prompt = script_calls[2][2][1].content
    assert "Retry history from previous failed attempts" in third_prompt
    assert "Latest AttemptReflection:" in third_prompt
    assert "Target role=button name='Submit'" in third_prompt


def test_reflection_diagnosing_third_party_boundary_stops_loop_early(tmp_path: Path) -> None:
    _, intent, investigation = _make_state()
    calls: list[tuple[str, str, list[Any]]] = []
    model = _FakeLoopModel(
        label="primary",
        calls=calls,
        structured_outputs={
            ReproScript: [
                ReproScript(summary="Attempt 1", code=VALID_SCRIPT),
                ReproScript(summary="Should not run", code=VALID_SCRIPT),
            ],
            AttemptReflection: [
                AttemptReflection(
                    what_failed="Submit control remained disabled",
                    likely_cause="External verification script could not execute in sandbox",
                    stopped_at_boundary="app_to_third_party",
                    is_boundary_block=True,
                    recommended_change="Escalate as third-party boundary block",
                )
            ],
        },
    )
    runner_calls = 0

    def _runner(target_url: str, attempt_dir: Path, repro_code: str) -> ReproProof:
        nonlocal runner_calls
        runner_calls += 1
        return _make_proof(
            attempt_dir,
            ReproOutcome.SCRIPT_ERROR,
            2,
            error="Element is disabled",
            page_evidence=PageEvidence(
                page_url="http://localhost:3000/",
                interactive_controls=[{"tag": "button", "name": "Submit", "disabled": True}],
            ),
        )

    recorded: list[RetryAttemptRecord] = []
    proof = execute_repro_with_retries(
        intent,
        investigation,
        "http://localhost:3000/",
        tmp_path / "art",
        model,
        max_retries=2,
        runner_fn=_runner,
        on_history=lambda h: recorded.__init__(h),
    )
    assert runner_calls == 1
    assert proof.outcome == ReproOutcome.BOUNDARY_BLOCKED
    assert proof.blocking_boundary == BoundaryType.APP_TO_THIRD_PARTY
    assert len(recorded) == 1
    assert recorded[0].outcome == ReproOutcome.BOUNDARY_BLOCKED
    assert recorded[0].reflection is not None


def test_repeat_identical_normalized_error_stops_before_attempt_3(tmp_path: Path) -> None:
    _, intent, investigation = _make_state()
    calls: list[tuple[str, str, list[Any]]] = []
    model = _FakeLoopModel(
        label="primary",
        calls=calls,
        structured_outputs={
            ReproScript: [
                ReproScript(summary="Attempt 1", code=VALID_SCRIPT),
                ReproScript(summary="Attempt 2", code=VALID_SCRIPT),
                ReproScript(summary="Should not run", code=VALID_SCRIPT),
            ],
            AttemptReflection: [
                AttemptReflection(
                    what_failed="Locator timeout",
                    likely_cause="Bad locator",
                    stopped_at_boundary="script_bug",
                    is_boundary_block=False,
                    recommended_change="Try another locator",
                ),
            ],
        },
    )
    runner_calls = 0

    def _runner(target_url: str, attempt_dir: Path, repro_code: str) -> ReproProof:
        nonlocal runner_calls
        runner_calls += 1
        return _make_proof(
            attempt_dir,
            ReproOutcome.SCRIPT_ERROR,
            2,
            error=(
                f"Timeout {10000 + runner_calls * 500}ms waiting for #missing at "
                f"/work/attempt_{runner_calls}/repro.py line {10 + runner_calls}"
            ),
        )

    recorded: list[RetryAttemptRecord] = []
    proof = execute_repro_with_retries(
        intent,
        investigation,
        "http://localhost:3000/",
        tmp_path / "art",
        model,
        max_retries=2,
        runner_fn=_runner,
        on_history=lambda h: recorded.__init__(h),
    )
    assert runner_calls == 2
    assert proof.attempt == 2
    assert proof.outcome == ReproOutcome.SCRIPT_ERROR
    assert len(recorded) == 2
    assert recorded[0].error_signature == recorded[1].error_signature


def test_stronger_fallback_model_used_at_most_once_on_runtime_script_error(tmp_path: Path) -> None:
    _, intent, investigation = _make_state()
    shared_calls: list[tuple[str, str, list[Any]]] = []
    primary = _FakeLoopModel(
        label="primary",
        calls=shared_calls,
        structured_outputs={
            ReproScript: [
                ReproScript(summary="Attempt 1 AST", code=INVALID_AST_SCRIPT),
                ReproScript(summary="Attempt 2 runtime", code=VALID_SCRIPT),
                ReproScript(summary="Attempt 4 primary again", code=VALID_SCRIPT),
            ],
            AttemptReflection: [
                AttemptReflection(
                    what_failed="Error A",
                    likely_cause="Bug A",
                    stopped_at_boundary="script_bug",
                    is_boundary_block=False,
                    recommended_change="Fix A",
                ),
                AttemptReflection(
                    what_failed="Error B",
                    likely_cause="Bug B",
                    stopped_at_boundary="script_bug",
                    is_boundary_block=False,
                    recommended_change="Fix B",
                ),
            ],
        },
    )
    fallback = _FakeLoopModel(
        label="fallback",
        calls=shared_calls,
        structured_outputs={
            ReproScript: [ReproScript(summary="Attempt 3 fallback", code=VALID_SCRIPT)],
        },
    )
    errors = ["First runtime error alpha", "Second runtime error beta", "Third runtime error gamma"]
    idx = 0

    def _runner(target_url: str, attempt_dir: Path, repro_code: str) -> ReproProof:
        nonlocal idx
        err = errors[idx]
        idx += 1
        return _make_proof(attempt_dir, ReproOutcome.SCRIPT_ERROR, 2, error=err)

    recorded: list[RetryAttemptRecord] = []
    execute_repro_with_retries(
        intent,
        investigation,
        "http://localhost:3000/",
        tmp_path / "art",
        primary,
        max_retries=3,
        runner_fn=_runner,
        reflect_model=primary,
        fallback_model=fallback,
        fallback_model_name="openai:stronger-model",
        primary_model_name="openai:base-model",
        on_history=lambda h: recorded.__init__(h),
    )

    models_used = [r.model_used for r in recorded]
    assert models_used == [
        "openai:base-model",
        "openai:base-model",
        "openai:stronger-model",
        "openai:base-model",
    ]
    assert models_used.count("openai:stronger-model") == 1


def test_get_stronger_repro_model_returns_none_when_equal(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("REPRO_FALLBACK_MODEL", "openai:same-model")
    assert get_stronger_repro_model("same-model") is None

    sentinel = object()
    monkeypatch.setenv("REPRO_FALLBACK_MODEL", "openai:stronger-model")
    monkeypatch.setattr("src.orchestrator.models.get_model_by_spec", lambda spec, **kw: sentinel)
    res = get_stronger_repro_model("openai:base-model")
    assert res == (sentinel, "openai:stronger-model")


def test_format_page_evidence_filters_hidden_controls_from_flagged_and_count() -> None:
    evidence_with_flagged = PageEvidence(
        page_url="http://localhost:3000/form",
        interactive_controls=[
            {"tag": "button", "name": "HiddenDisabled", "disabled": True, "visible": False},
            {"tag": "button", "name": "HiddenAriaDisabled", "aria_disabled": "true", "visible": False},
            {"tag": "input", "name": "HiddenAriaInvalid", "aria_invalid": "true", "visible": False},
            {"tag": "button", "name": "VisibleDisabled", "disabled": True, "visible": True},
            {"tag": "input", "name": "ImplicitVisibleInvalid", "aria_invalid": "true"},
        ],
    )
    formatted = _format_page_evidence(evidence_with_flagged)
    assert "HiddenDisabled" not in formatted
    assert "HiddenAriaDisabled" not in formatted
    assert "HiddenAriaInvalid" not in formatted
    assert "VisibleDisabled" in formatted
    assert "ImplicitVisibleInvalid" in formatted

    evidence_count_only = PageEvidence(
        page_url="http://localhost:3000/form",
        interactive_controls=[
            {"tag": "button", "name": "HiddenEnabled", "visible": False},
            {"tag": "button", "name": "HiddenDisabled", "disabled": True, "visible": False},
            {"tag": "button", "name": "VisibleEnabled", "visible": True},
            {"tag": "input", "name": "ImplicitVisible"},
        ],
    )
    formatted_count = _format_page_evidence(evidence_count_only)
    assert "disabled_or_invalid_controls:" not in formatted_count
    assert "interactive_controls_count: 2" in formatted_count


def test_format_page_evidence_filters_hidden_alerts() -> None:
    evidence = PageEvidence(
        page_url="http://localhost:3000/form",
        status_and_alerts=[
            {"role": "alert", "text": "HIDDEN_STALE_ERROR", "visible": False},
            {"role": "alert", "text": "VISIBLE_ACTIVE_ERROR", "visible": True},
            {"role": "status", "text": "IMPLICIT_VISIBLE_STATUS"},
        ],
    )
    formatted = _format_page_evidence(evidence)
    assert "HIDDEN_STALE_ERROR" not in formatted
    assert "VISIBLE_ACTIVE_ERROR" in formatted
    assert "IMPLICIT_VISIBLE_STATUS" in formatted


def test_reflect_and_retry_history_exclude_hidden_alert_text(tmp_path: Path) -> None:
    _, intent, investigation = _make_state()
    evidence = PageEvidence(
        page_url="http://localhost:3000/form",
        status_and_alerts=[
            {"role": "alert", "text": "SECRET_HIDDEN_ALERT", "visible": False},
            {"role": "alert", "text": "SHOWN_ALERT", "visible": True},
        ],
    )
    proof = _make_proof(
        tmp_path / "attempt_1",
        ReproOutcome.SCRIPT_ERROR,
        2,
        error="Click failed",
        page_evidence=evidence,
    )
    history = [
        RetryAttemptRecord(
            attempt=1,
            outcome=ReproOutcome.SCRIPT_ERROR,
            exit_code=2,
            error="Click failed",
            page_evidence=evidence,
        )
    ]

    history_text = _format_retry_history(history)
    assert "SECRET_HIDDEN_ALERT" not in history_text
    assert "SHOWN_ALERT" in history_text

    messages = build_reflect_failure_messages(
        "sys",
        intent,
        investigation,
        proof,
        VALID_SCRIPT,
        retry_history=history,
    )
    human_text = messages[1].content
    assert "SECRET_HIDDEN_ALERT" not in human_text
    assert "SHOWN_ALERT" in human_text


def test_build_investigate_user_message_omits_empty_feature_map_and_includes_explicit() -> None:
    _, intent, _ = _make_state()
    expected_intent = f"BugIntent:\n{intent.model_dump_json(indent=2)}\n\n{REPO_PATH_NOTE}"

    default_msg = build_investigate_user_message(intent)
    assert default_msg.content == expected_intent
    assert "feature_map.md" not in default_msg.content

    empty_msg = build_investigate_user_message(intent, feature_map="")
    assert empty_msg.content == expected_intent
    assert "feature_map.md" not in empty_msg.content

    whitespace_msg = build_investigate_user_message(intent, feature_map="   \n\t  ")
    assert whitespace_msg.content == expected_intent
    assert "feature_map.md" not in whitespace_msg.content

    explicit_msg = build_investigate_user_message(intent, feature_map="- /login -> src/login.tsx")
    assert explicit_msg.content == f"{expected_intent}\n\nfeature_map.md:\n- /login -> src/login.tsx"

    explicit_with_path = build_investigate_user_message(
        intent,
        feature_map="- /login -> src/login.tsx",
        feature_map_path="docs/feature_map.md",
    )
    assert (
        explicit_with_path.content
        == f"{expected_intent}\n\nfeature_map.md (docs/feature_map.md):\n- /login -> src/login.tsx"
    )


def test_failed_reflection_does_not_end_the_run(tmp_path: Path) -> None:
    _, intent, investigation = _make_state()

    class _Broken:
        def with_structured_output(self, schema: Any, **_: Any) -> Any:
            raise RuntimeError("reflection model unavailable")

    model = _FakeLoopModel(
        label="primary",
        calls=[],
        structured_outputs={ReproScript: [ReproScript(summary="try", code=VALID_SCRIPT) for _ in range(2)]},
    )
    outcomes = [(ReproOutcome.SCRIPT_ERROR, 2, "missing locator"), (ReproOutcome.ASSERTION_FAILED, 1, "bug")]

    def _runner(url: str, attempt_dir: Path, code: str) -> ReproProof:
        outcome, exit_code, error = outcomes.pop(0)
        return _make_proof(attempt_dir, outcome, exit_code, error=error)

    proof = execute_repro_with_retries(
        intent, investigation, "http://localhost:3000/", tmp_path, model, runner_fn=_runner, reflect_model=_Broken()
    )
    assert proof.outcome == ReproOutcome.ASSERTION_FAILED
    assert proof.attempt == 2


def test_an_error_while_running_is_not_treated_as_a_rejected_script(tmp_path: Path) -> None:
    """Only the check before the run may reject a script. The same error from the runner is a real fault."""
    _, intent, investigation = _make_state()

    def _broken_runner(*args: Any, **kwargs: Any) -> ReproProof:
        raise InvalidScriptError("raised while running")

    model = _FakeLoopModel(structured_outputs={ReproScript: [ReproScript(summary="Check form", code=VALID_SCRIPT)]})
    with pytest.raises(InvalidScriptError, match="raised while running"):
        execute_repro_with_retries(
            intent, investigation, "http://app.test", tmp_path, model, max_retries=0, runner_fn=_broken_runner
        )
