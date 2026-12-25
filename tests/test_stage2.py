"""Unit tests for Stage 2: investigate, containerized reproduce, and deterministic Gate 2B."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage
from langchain_core.outputs import ChatGeneration, ChatResult

from src.orchestrator.classify import run_classify
from src.orchestrator.event_logger import EventLogger
from src.orchestrator.repo_agent import create_repo_agent, load_feature_map
from src.orchestrator.schemas import BugIntent, BugReportInput, EventType, RunStatus, StageName
from src.orchestrator.stage2_repro import run_stage2
from src.orchestrator.stage2_schemas import (
    AttemptReflection,
    DiagnosticReport,
    InvestigationFindings,
    InvestigationSummary,
    ReproScript,
    TriageTag,
)
from src.orchestrator.state import create_initial_state
from src.sandbox.results import ReproOutcome, ReproProof


class _FakeStage2Model(BaseChatModel):
    """Scripted BaseChatModel supporting Deep Agents tool calls and structured outputs."""

    tool_replies: list[AIMessage] = []
    structured_outputs: dict[type[Any], list[Any]] = {}
    capture: dict[str, Any] = {}
    loop_forever: bool = False

    def _generate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: Any = None,
        **kwargs: Any,
    ) -> ChatResult:
        calls = self.capture.setdefault("tool_loop_calls", [])
        calls.append(len(messages))
        if self.loop_forever:
            msg = AIMessage(
                content="",
                tool_calls=[{"id": f"loop-{len(calls)}", "name": "ls", "args": {"path": "/"}}],
            )
            return ChatResult(generations=[ChatGeneration(message=msg)])
        msg = self.tool_replies.pop(0) if self.tool_replies else AIMessage(content="Done.")
        return ChatResult(generations=[ChatGeneration(message=msg)])

    def bind_tools(self, tools: Any, **kwargs: Any) -> _FakeStage2Model:
        self.capture["bound_tools"] = [getattr(t, "name", str(t)) for t in tools]
        return self

    def with_structured_output(self, schema: type[Any], **kwargs: Any) -> Any:
        outputs = self.structured_outputs[schema]
        capture = self.capture

        class _Structured:
            def invoke(self, messages: list[Any]) -> Any:
                capture.setdefault("structured_calls", []).append((schema.__name__, messages))
                val = outputs.pop(0)
                if isinstance(val, Exception):
                    raise val
                return val

        return _Structured()

    @property
    def _llm_type(self) -> str:
        return "fake-stage2"


SAMPLE_REPRO_CODE = (
    "from playwright.sync_api import expect\n"
    "def repro(page, target_url: str) -> None:\n"
    "    page.goto(target_url)\n"
    "    page.locator('#promo-code').fill('SAVE20')\n"
    "    page.locator('#apply-promo').click()\n"
    "    expect(page.locator('#total')).to_have_text('$80.00')\n"
)


def _make_proof(attempt_dir: Path, outcome: ReproOutcome, exit_code: int, *, error: str | None = None) -> ReproProof:
    artifacts = attempt_dir / "artifacts"
    artifacts.mkdir(parents=True, exist_ok=True)
    script = attempt_dir / "repro.py"
    script.write_text(SAMPLE_REPRO_CODE, encoding="utf-8")
    failure_png = artifacts / "failure.png"
    if outcome in (ReproOutcome.ASSERTION_FAILED, ReproOutcome.SCRIPT_ERROR):
        failure_png.write_bytes(b"\x89PNG\r\n\x1a\n")
    return ReproProof(
        outcome=outcome,
        exit_code=exit_code,
        error=error,
        repro_script_path=str(script),
        artifacts_dir=str(artifacts),
        failure_screenshot_path=str(failure_png) if failure_png.is_file() else None,
        trace_path=str(artifacts / "trace.zip"),
        console_errors=[],
        network_errors=[{"status": 500, "url": "/api/apply-promo"}] if outcome == ReproOutcome.ASSERTION_FAILED else [],
    )


def test_deepagents_permissions_block_secrets_writes_and_traversal(tmp_path: Path) -> None:
    """Deep Agents FilesystemPermission blocks .env, .dev.vars, node_modules, writes, and escapes."""
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "app.js").write_text("const promo = 'SAVE20';\n", encoding="utf-8")
    (tmp_path / "node_modules").mkdir()
    (tmp_path / "node_modules" / "lib.js").write_text("promo inside deps\n", encoding="utf-8")
    (tmp_path / ".env").write_text("OPENAI_API_KEY=secret-promo\n", encoding="utf-8")
    (tmp_path / ".dev.vars").write_text("DEV_SECRET=promo\n", encoding="utf-8")
    (tmp_path / "feature_map.md").write_text("# Map\n- Checkout: src/app.js", encoding="utf-8")

    assert "Checkout: src/app.js" in load_feature_map(tmp_path)
    assert load_feature_map(tmp_path / "src") == ""

    model = _FakeStage2Model(
        tool_replies=[
            AIMessage(
                content="",
                tool_calls=[
                    {"id": "1", "name": "read_file", "args": {"file_path": "/src/app.js"}},
                    {"id": "2", "name": "read_file", "args": {"file_path": "/.env"}},
                    {"id": "3", "name": "read_file", "args": {"file_path": "/.dev.vars"}},
                    {"id": "4", "name": "read_file", "args": {"file_path": "/node_modules/lib.js"}},
                    {"id": "5", "name": "read_file", "args": {"file_path": "/../outside.txt"}},
                    {"id": "6", "name": "write_file", "args": {"file_path": "/src/pwn.js", "content": "x"}},
                    {"id": "7", "name": "grep", "args": {"pattern": "promo"}},
                ],
            ),
            AIMessage(content="Done inspecting."),
        ],
    )
    agent = create_repo_agent(tmp_path, model, system_prompt="Inspect files.", read_only=True)
    result = agent.invoke({"messages": [{"role": "user", "content": "Check repo files"}]})
    by_id = {m.tool_call_id: str(m.content) for m in result["messages"] if m.type == "tool"}

    assert "SAVE20" in by_id["1"]
    assert "permission denied" in by_id["2"].lower()
    assert "permission denied" in by_id["3"].lower()
    assert "permission denied" in by_id["4"].lower()
    assert "traversal" in by_id["5"].lower()
    assert "permission denied" in by_id["6"].lower()
    assert not (tmp_path / "src" / "pwn.js").exists()
    assert "/src/app.js" in by_id["7"]
    assert ".env" not in by_id["7"]
    assert "node_modules" not in by_id["7"]


def test_stage2_investigates_reproduces_in_attempt_dir_and_passes_gate_2b(tmp_path: Path) -> None:
    """Stage 2 runs investigate -> attempt_1/ docker runner -> classify -> Gate 2B COMPLETE."""
    repo_root = Path(__file__).resolve().parent.parent / "demo_app"
    artifacts_dir = tmp_path / "run_artifacts"
    log_path = tmp_path / "stage2.jsonl"
    logger = EventLogger(log_path)

    state = create_initial_state(BugReportInput(text="Promo SAVE20 fails on checkout"), run_id="run-demo")
    state["intent"] = BugIntent(
        page="/",
        expected_behavior="Entering SAVE20 and clicking Apply Promo updates #total to $80.00",
        actual_behavior="Total stays $100.00 and API errors",
        possible_failure="POST /api/apply-promo returns 500 or fails to update total",
        missing_info=[],
    )

    seen_dirs: list[Path] = []

    def _fake_docker_runner(target_url: str, attempt_dir: Path, repro_code: str) -> ReproProof:
        seen_dirs.append(Path(attempt_dir))
        assert "def repro(" in repro_code
        return _make_proof(Path(attempt_dir), ReproOutcome.ASSERTION_FAILED, 1, error="Expected $80.00")

    model = _FakeStage2Model(
        tool_replies=[
            AIMessage(
                content="",
                tool_calls=[
                    {"id": "tc-1", "name": "grep", "args": {"pattern": "apply-promo"}},
                    {"id": "tc-2", "name": "read_file", "args": {"file_path": "/.env"}},
                ],
            ),
            AIMessage(content="Found server.py and app.js handlers."),
        ],
        structured_outputs={
            InvestigationSummary: [
                InvestigationSummary(
                    findings=InvestigationFindings(
                        guilty_files=["server.py", "app.js"],
                        route="/",
                        selectors=["#promo-code", "#apply-promo", "#total"],
                        repro_hypothesis="Apply SAVE20 and verify #total changes to $80.00",
                    ),
                    reason="Located promo endpoint and UI handler.",
                )
            ],
            ReproScript: [ReproScript(summary="Check SAVE20 discount", code=f"```python\n{SAMPLE_REPRO_CODE}```")],
            DiagnosticReport: [
                DiagnosticReport(
                    proof_match="same_failure",
                    reproduced=True,
                    triage_tag=TriageTag.DATA_STATE,
                    confidence=0.92,
                    guilty_files=["server.py"],
                    evidence_summary="POST /api/apply-promo returned HTTP 500 and #total stayed $100.00.",
                )
            ],
        },
    )

    result = run_stage2(
        state, repo_root, "http://demo:8000/", artifacts_dir,
        model=model, logger=logger, runner_fn=_fake_docker_runner,
    )

    assert seen_dirs == [artifacts_dir / "attempt_1"]
    assert result.status == RunStatus.COMPLETE
    assert result.proceed_to_stage3 is True
    assert result.diagnosis.reproduced is True
    assert result.diagnosis.triage_tag == TriageTag.DATA_STATE
    assert result.repro_script_path == str(artifacts_dir / "attempt_1" / "repro.py")

    proof = state["scratchpad"]["repro_proof"]
    assert proof["outcome"] == "assertion_failed"
    assert proof["attempt"] == 1

    records = [json.loads(line) for line in log_path.read_text(encoding="utf-8").splitlines()]
    assert [(r["stage"], r["event"]) for r in records] == [
        (StageName.INVESTIGATE.value, EventType.STAGE_STARTED.value),
        (StageName.INVESTIGATE.value, EventType.STAGE_COMPLETED.value),
        (StageName.REPRODUCE.value, EventType.STAGE_STARTED.value),
        (StageName.REPRODUCE.value, EventType.STAGE_COMPLETED.value),
        (StageName.CLASSIFY.value, EventType.STAGE_STARTED.value),
        (StageName.CLASSIFY.value, EventType.STAGE_COMPLETED.value),
    ]


def test_stage2_retries_only_script_error_with_per_attempt_isolation(tmp_path: Path) -> None:
    """Step B isolates retries into attempt_1/ and attempt_2/, and stops immediately on env_error."""
    (tmp_path / "repo").mkdir()
    state = create_initial_state(BugReportInput(text="Button broken"), run_id="run-retry")
    state["intent"] = BugIntent(
        page="/", expected_behavior="Opens modal", actual_behavior="Nothing", possible_failure="Handler", missing_info=[]
    )

    seen_dirs: list[Path] = []

    def _fake_runner(target_url: str, attempt_dir: Path, repro_code: str) -> ReproProof:
        seen_dirs.append(Path(attempt_dir))
        if len(seen_dirs) == 1:
            return _make_proof(Path(attempt_dir), ReproOutcome.SCRIPT_ERROR, 2, error="Locator #bad not found")
        return _make_proof(Path(attempt_dir), ReproOutcome.PASSED, 0)

    model = _FakeStage2Model(
        tool_replies=[AIMessage(content="Found #join")],
        structured_outputs={
            InvestigationSummary: [
                InvestigationSummary(
                    findings=InvestigationFindings(
                        guilty_files=["src/Nav.tsx"], route="/", selectors=["#join"], repro_hypothesis="Click #join"
                    ),
                    reason="Found button.",
                )
            ],
            ReproScript: [
                ReproScript(summary="Attempt 1", code=SAMPLE_REPRO_CODE),
                ReproScript(summary="Attempt 2", code=SAMPLE_REPRO_CODE),
            ],
            AttemptReflection: [
                AttemptReflection(
                    what_failed="Locator #bad timed out",
                    likely_cause="Wrong selector used in attempt 1",
                    stopped_at_boundary="script_bug",
                    is_boundary_block=False,
                    recommended_change="Use verified selector #join",
                )
            ],
            DiagnosticReport: [
                DiagnosticReport(
                    proof_match="same_failure",
                    reproduced=True,  # Hallucinated True despite PASSED outcome -> must be clamped!
                    triage_tag=TriageTag.UI_FUNCTIONAL,
                    confidence=0.99,
                    guilty_files=["src/Nav.tsx"],
                    evidence_summary="Hallucinated reproduction.",
                )
            ],
        },
    )

    result = run_stage2(
        state, tmp_path / "repo", "http://app:8000/", tmp_path / "art",
        model=model, runner_fn=_fake_runner,
    )
    assert seen_dirs == [tmp_path / "art" / "attempt_1", tmp_path / "art" / "attempt_2"]
    assert state["scratchpad"]["repro_proof"]["attempt"] == 2
    assert (tmp_path / "art" / "attempt_1" / "artifacts" / "failure.png").is_file()
    assert not (tmp_path / "art" / "attempt_2" / "artifacts" / "failure.png").exists()
    assert result.diagnosis.reproduced is False
    assert result.proceed_to_stage3 is False
    assert result.status == RunStatus.ESCALATED


@pytest.mark.parametrize("outcome", [ReproOutcome.PASSED, ReproOutcome.SCRIPT_ERROR, ReproOutcome.ENV_ERROR])
def test_classify_gate_2b_deterministically_clamps_non_assertion_outcomes(
    tmp_path: Path, outcome: ReproOutcome
) -> None:
    """Gate 2B forces reproduced=False and proceed_to_stage3=False unless outcome is assertion_failed."""
    state = create_initial_state(BugReportInput(text="Bug"), run_id="run-clamp")
    state["intent"] = BugIntent(
        page="/", expected_behavior="ok", actual_behavior="bad", possible_failure="bug", missing_info=[]
    )
    state["scratchpad"]["investigation"] = InvestigationSummary(
        findings=InvestigationFindings(guilty_files=["a.py"], route="/", selectors=["#x"], repro_hypothesis="check"),
        reason="found",
    ).model_dump(mode="json")
    exit_code = {ReproOutcome.PASSED: 0, ReproOutcome.SCRIPT_ERROR: 2, ReproOutcome.ENV_ERROR: 3}[outcome]
    state["scratchpad"]["repro_proof"] = _make_proof(tmp_path / "attempt_1", outcome, exit_code).model_dump(mode="json")

    model = _FakeStage2Model(
        structured_outputs={
            DiagnosticReport: [
                DiagnosticReport(
                    proof_match="same_failure",
                    reproduced=True,
                    triage_tag=TriageTag.UI_FUNCTIONAL,
                    confidence=0.95,
                    guilty_files=["a.py"],
                    evidence_summary="LLM tried to mark reproduced=True.",
                )
            ]
        }
    )

    result = run_classify(state, model=model)
    assert result.diagnosis.reproduced is False
    assert result.proceed_to_stage3 is False
    assert result.status == RunStatus.ESCALATED


def test_stage2_skips_reproduce_and_classify_when_no_leads_found(tmp_path: Path) -> None:
    """Gate 2A escalates immediately when investigate finds no leads, skipping Docker."""
    (tmp_path / "repo").mkdir()
    state = create_initial_state(BugReportInput(text="Billing PDF broken"), run_id="run-no-leads")
    state["intent"] = BugIntent(
        page="/billing", expected_behavior="Downloads PDF", actual_behavior="Not found",
        possible_failure="Missing billing route", missing_info=[],
    )

    def _fail_if_called(*args: Any, **kwargs: Any) -> ReproProof:
        raise AssertionError("Runner should not execute when Gate 2A rejects")

    model = _FakeStage2Model(
        tool_replies=[AIMessage(content="No billing files.")],
        structured_outputs={
            InvestigationSummary: [InvestigationSummary(findings=None, reason="No billing feature in repo.")],
        },
    )

    result = run_stage2(
        state, tmp_path / "repo", "http://app:9999/", tmp_path / "art",
        model=model, runner_fn=_fail_if_called,
    )
    assert "repro_proof" not in state["scratchpad"]
    assert result.status == RunStatus.ESCALATED
    assert result.proceed_to_stage3 is False
    assert result.diagnosis.triage_tag == TriageTag.UNREPRODUCIBLE


def test_investigate_handles_graph_recursion_error_as_escalation(tmp_path: Path) -> None:
    """Hitting LangGraph recursion_limit escalates cleanly instead of crashing into FAILED."""
    (tmp_path / "repo").mkdir()
    log_path = tmp_path / "recursion.jsonl"
    logger = EventLogger(log_path)
    state = create_initial_state(BugReportInput(text="Mystery bug"), run_id="run-rec")
    state["intent"] = BugIntent(
        page="/", expected_behavior="works", actual_behavior="fails", possible_failure="unknown", missing_info=[]
    )

    def _fail_if_called(*args: Any, **kwargs: Any) -> ReproProof:
        raise AssertionError("Runner should not execute after recursion escalation")

    result = run_stage2(
        state, tmp_path / "repo", "http://app:9999/", tmp_path / "art",
        model=_FakeStage2Model(
            loop_forever=True,
            structured_outputs={InvestigationSummary: [InvestigationSummary(findings=None, reason="No leads.")]},
        ),
        logger=logger, max_search_turns=2, runner_fn=_fail_if_called,
    )
    assert result.status == RunStatus.ESCALATED
    assert result.proceed_to_stage3 is False
    assert "recursion limit" in result.diagnosis.evidence_summary.lower()


def test_stage2_requires_intent_and_logs_failures(tmp_path: Path) -> None:
    """Missing Stage 1 intent raises ValueError, and LLM errors log stage_failed."""
    empty_state = create_initial_state(BugReportInput(text="Broken"), run_id="run-no-intent")
    with pytest.raises(ValueError, match="requires state\\['intent'\\]"):
        run_stage2(empty_state, tmp_path, "http://app:8000/", tmp_path / "art")

    log_path = tmp_path / "fail.jsonl"
    logger = EventLogger(log_path)
    state = create_initial_state(BugReportInput(text="Broken"), run_id="run-fail")
    state["intent"] = BugIntent(
        page="/", expected_behavior="ok", actual_behavior="err", possible_failure="err", missing_info=[]
    )
    broken_model = _FakeStage2Model(
        tool_replies=[AIMessage(content="done")],
        structured_outputs={InvestigationSummary: [RuntimeError("Stage 2 LLM down")]},
    )

    with pytest.raises(RuntimeError, match="Stage 2 LLM down"):
        run_stage2(state, tmp_path, "http://app:8000/", tmp_path / "art", model=broken_model, logger=logger)

    assert state["status"] == RunStatus.FAILED
    records = [json.loads(line) for line in log_path.read_text(encoding="utf-8").splitlines()]
    assert [(r["stage"], r["event"]) for r in records] == [
        (StageName.INVESTIGATE.value, EventType.STAGE_STARTED.value),
        (StageName.INVESTIGATE.value, EventType.STAGE_FAILED.value),
    ]


def test_stage2_ast_validator_blocks_bad_script_before_docker_and_retries(tmp_path: Path) -> None:
    """Bad repro.py is rejected via AST before calling Docker, then retried with prior_error."""
    (tmp_path / "repo").mkdir()
    state = create_initial_state(BugReportInput(text="Button broken"), run_id="run-ast")
    state["intent"] = BugIntent(
        page="/", expected_behavior="Opens modal", actual_behavior="Nothing", possible_failure="Handler", missing_info=[]
    )

    docker_calls: list[Path] = []

    def _fake_runner(target_url: str, attempt_dir: Path, repro_code: str) -> ReproProof:
        docker_calls.append(Path(attempt_dir))
        return _make_proof(Path(attempt_dir), ReproOutcome.ASSERTION_FAILED, 1, error="Modal stayed hidden")

    model = _FakeStage2Model(
        tool_replies=[AIMessage(content="Found #join")],
        structured_outputs={
            InvestigationSummary: [
                InvestigationSummary(
                    findings=InvestigationFindings(
                        guilty_files=["src/Nav.tsx"], route="/", selectors=["#join"], repro_hypothesis="Click #join"
                    ),
                    reason="Found button.",
                )
            ],
            ReproScript: [
                ReproScript(summary="Bad attempt", code="import time\ndef repro(page, url):\n    while True:\n        time.sleep(1)\n"),
                ReproScript(summary="Clean retry", code=SAMPLE_REPRO_CODE),
            ],
            DiagnosticReport: [
                DiagnosticReport(
                    proof_match="same_failure",
                    reproduced=True,
                    triage_tag=TriageTag.UI_FUNCTIONAL,
                    confidence=0.9,
                    guilty_files=["src/Nav.tsx"],
                    evidence_summary="Modal did not open.",
                )
            ],
        },
    )

    result = run_stage2(
        state, tmp_path / "repo", "http://app:8000/", tmp_path / "art",
        model=model, runner_fn=_fake_runner,
    )
    assert docker_calls == [tmp_path / "art" / "attempt_2"]
    assert (tmp_path / "art" / "attempt_1" / "artifacts" / "error.txt").is_file()
    call_schemas = [name for name, _ in model.capture.get("structured_calls", [])]
    assert "AttemptReflection" not in call_schemas
    assert result.status == RunStatus.COMPLETE
    assert result.proceed_to_stage3 is True
