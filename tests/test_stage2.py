"""Unit and local Playwright integration tests for investigate, reproduce, and classify."""

from __future__ import annotations

import json
import threading
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage
from langchain_core.outputs import ChatGeneration, ChatResult

from demo_app.server import create_server
from src.orchestrator.event_logger import EventLogger
from src.orchestrator.repo_agent import create_repo_agent, load_feature_map
from src.orchestrator.schemas import BugIntent, BugReportInput, EventType, RunStatus, StageName
from src.orchestrator.stage2_repro import run_stage2
from src.orchestrator.stage2_schemas import (
    DiagnosticReport,
    InvestigationFindings,
    InvestigationSummary,
    ReproPlan,
    ReproStep,
    TriageTag,
)
from src.orchestrator.state import create_initial_state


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


@pytest.fixture()
def demo_server_url() -> Iterator[str]:
    """Start the demo checkout app on an ephemeral localhost port."""
    server = create_server("127.0.0.1", 0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}/"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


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


def test_stage2_reproduces_demo_app_bug_end_to_end(demo_server_url: str, tmp_path: Path) -> None:
    """Separated investigate -> reproduce -> classify reproduces SAVE20 and logs each stage."""
    repo_root = Path(__file__).resolve().parent.parent / "demo_app"
    artifacts_dir = tmp_path / "artifacts"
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

    capture: dict[str, Any] = {}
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
            ReproPlan: [
                ReproPlan(
                    summary="Verify SAVE20 promo code applies 20% discount",
                    steps=[
                        ReproStep(action="goto", value="/"),
                        ReproStep(action="fill", selector="#promo-code", value="SAVE20"),
                        ReproStep(action="click", selector="#apply-promo"),
                        ReproStep(action="assert_text", selector="#total", value="$80.00", timeout_ms=2000),
                    ],
                )
            ],
            DiagnosticReport: [
                DiagnosticReport(
                    reproduced=True,
                    triage_tag=TriageTag.DATA_STATE,
                    confidence=0.92,
                    guilty_files=["server.py"],
                    evidence_summary="POST /api/apply-promo returned HTTP 500 and #total stayed $100.00.",
                )
            ],
        },
        capture=capture,
    )

    result = run_stage2(state, repo_root, demo_server_url, artifacts_dir, model=model, logger=logger)

    assert result.status == RunStatus.COMPLETE
    assert result.proceed_to_stage3 is True
    assert result.diagnosis.reproduced is True
    assert result.diagnosis.triage_tag == TriageTag.DATA_STATE
    assert result.diagnosis.repro_plan_path == str(artifacts_dir / "repro_plan.json")
    assert Path(result.diagnosis.repro_plan_path).is_file()
    assert (artifacts_dir / "failure.png").is_file()
    assert (artifacts_dir / "trace.zip").is_file()

    proof = state["scratchpad"]["repro_proof"]
    assert proof["outcome"] == "assertion_failed"
    assert proof["attempts"] == 1
    assert any(err.get("status") == 500 for err in proof["network_errors"])

    records = [json.loads(line) for line in log_path.read_text(encoding="utf-8").splitlines()]
    assert [(r["stage"], r["event"]) for r in records] == [
        (StageName.INVESTIGATE.value, EventType.STAGE_STARTED.value),
        (StageName.INVESTIGATE.value, EventType.STAGE_COMPLETED.value),
        (StageName.REPRODUCE.value, EventType.STAGE_STARTED.value),
        (StageName.REPRODUCE.value, EventType.STAGE_COMPLETED.value),
        (StageName.CLASSIFY.value, EventType.STAGE_STARTED.value),
        (StageName.CLASSIFY.value, EventType.STAGE_COMPLETED.value),
    ]
    assert records[0]["payload"]["has_feature_map"] is True


def test_stage2_skips_reproduce_and_classify_when_no_leads_found(tmp_path: Path) -> None:
    """Gate 2A escalates immediately when investigate finds no leads, skipping Playwright."""
    (tmp_path / "repo").mkdir()
    state = create_initial_state(BugReportInput(text="Billing PDF broken"), run_id="run-no-leads")
    state["intent"] = BugIntent(
        page="/billing",
        expected_behavior="Downloads PDF",
        actual_behavior="Not found",
        possible_failure="Missing billing route",
        missing_info=[],
    )

    runner_called = {"flag": False}

    def _fail_if_called(*args: Any, **kwargs: Any) -> dict[str, Any]:
        runner_called["flag"] = True
        raise AssertionError("Playwright runner should not run when Gate 2A rejects")

    model = _FakeStage2Model(
        tool_replies=[AIMessage(content="No billing files in this repo.")],
        structured_outputs={
            InvestigationSummary: [
                InvestigationSummary(
                    findings=None,
                    reason="No billing feature or matching files exist in this repository.",
                )
            ],
        },
    )

    result = run_stage2(
        state, tmp_path / "repo", "http://127.0.0.1:9999/", tmp_path / "art",
        model=model, runner_fn=_fail_if_called,
    )
    assert runner_called["flag"] is False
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

    runner_called = {"flag": False}

    def _fail_if_called(*args: Any, **kwargs: Any) -> dict[str, Any]:
        runner_called["flag"] = True
        raise AssertionError("Playwright runner should not run after recursion escalation")

    model = _FakeStage2Model(loop_forever=True)
    result = run_stage2(
        state, tmp_path / "repo", "http://127.0.0.1:9999/", tmp_path / "art",
        model=model, logger=logger, max_search_turns=2, runner_fn=_fail_if_called,
    )
    assert runner_called["flag"] is False
    assert result.status == RunStatus.ESCALATED
    assert result.proceed_to_stage3 is False
    assert "recursion limit" in result.diagnosis.evidence_summary.lower()
    records = [json.loads(line) for line in log_path.read_text(encoding="utf-8").splitlines()]
    assert [(r["stage"], r["event"]) for r in records] == [
        (StageName.INVESTIGATE.value, EventType.STAGE_STARTED.value),
        (StageName.INVESTIGATE.value, EventType.STAGE_COMPLETED.value),
    ]


def test_stage2_retries_selector_error_and_escalates_infra_or_low_confidence(tmp_path: Path) -> None:
    """Reproduce retries script_error once and Gate 2B escalates infra/low-confidence diagnoses."""
    (tmp_path / "repo").mkdir()
    state = create_initial_state(BugReportInput(text="Button broken"), run_id="run-esc")
    state["intent"] = BugIntent(
        page="/",
        expected_behavior="Opens modal",
        actual_behavior="Nothing happens",
        possible_failure="Missing handler or outage",
        missing_info=[],
    )

    runner_calls = {"count": 0}

    def _fake_runner(target_url: str, out_dir: Path, repro_fn: Any) -> dict[str, Any]:
        runner_calls["count"] += 1
        out_dir.mkdir(parents=True, exist_ok=True)
        (out_dir / "console.json").write_text("[]", encoding="utf-8")
        (out_dir / "network_errors.json").write_text('[{"status": 503, "url": "/api"}]', encoding="utf-8")
        if runner_calls["count"] == 1:
            try:
                repro_fn(None, target_url)
            except Exception as exc:
                return {"passed": False, "error": str(exc), "artifacts_dir": str(out_dir)}
        return {
            "passed": False,
            "error": "Expected visible #modal",
            "artifacts_dir": str(out_dir),
            "console_path": str(out_dir / "console.json"),
            "network_errors_path": str(out_dir / "network_errors.json"),
        }

    model = _FakeStage2Model(
        tool_replies=[AIMessage(content="Inspected repo.")],
        structured_outputs={
            InvestigationSummary: [
                InvestigationSummary(
                    findings=InvestigationFindings(
                        guilty_files=[], route="/", selectors=["#join"], repro_hypothesis="Click #join"
                    ),
                    reason="Found join button selector.",
                )
            ],
            ReproPlan: [
                ReproPlan(summary="Bad selector", steps=[ReproStep(action="click", selector="#bad")]),
                ReproPlan(summary="Fixed selector", steps=[ReproStep(action="assert_visible", selector="#modal")]),
            ],
            DiagnosticReport: [
                DiagnosticReport(
                    reproduced=True,
                    triage_tag=TriageTag.INFRA_DEPENDENCY,
                    confidence=0.95,
                    guilty_files=[],
                    evidence_summary="Upstream API returned 503.",
                )
            ],
        },
    )

    result = run_stage2(
        state, tmp_path / "repo", "http://127.0.0.1:9999/", tmp_path / "art",
        model=model, runner_fn=_fake_runner,
    )
    assert runner_calls["count"] == 2
    assert state["scratchpad"]["repro_proof"]["attempts"] == 2
    assert result.status == RunStatus.ESCALATED
    assert result.proceed_to_stage3 is False
    assert state["status"] == RunStatus.ESCALATED


def test_stage2_requires_intent_and_logs_failures(tmp_path: Path) -> None:
    """Missing Stage 1 intent raises ValueError, and LLM errors log stage_failed."""
    empty_state = create_initial_state(BugReportInput(text="Broken"), run_id="run-no-intent")
    with pytest.raises(ValueError, match="requires state\\['intent'\\]"):
        run_stage2(empty_state, tmp_path, "http://127.0.0.1:8000/", tmp_path / "art")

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
        run_stage2(state, tmp_path, "http://127.0.0.1:8000/", tmp_path / "art", model=broken_model, logger=logger)

    assert state["status"] == RunStatus.FAILED
    records = [json.loads(line) for line in log_path.read_text(encoding="utf-8").splitlines()]
    assert [(r["stage"], r["event"]) for r in records] == [
        (StageName.INVESTIGATE.value, EventType.STAGE_STARTED.value),
        (StageName.INVESTIGATE.value, EventType.STAGE_FAILED.value),
    ]
