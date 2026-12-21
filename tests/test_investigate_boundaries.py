"""Unit tests for boundary-aware investigation wiring and Gate 2A UI selector rules."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage
from langchain_core.outputs import ChatGeneration, ChatResult

from src.orchestrator.event_logger import EventLogger
from src.orchestrator.investigate import run_investigate
from src.orchestrator.schemas import BugIntent, BugReportInput, EventType, RunStatus, StageName
from src.orchestrator.stage2_schemas import (
    BoundaryCrossing,
    BoundaryType,
    InvestigationFindings,
    InvestigationSummary,
)
from src.orchestrator.state import create_initial_state


class _FakeInvestigateModel(BaseChatModel):
    """Scripted chat model recording agent message histories and structured output calls."""

    tool_replies: list[AIMessage] = []
    structured_summaries: list[InvestigationSummary] = []
    capture: dict[str, Any] = {}
    loop_on_followup: bool = False

    def _generate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: Any = None,
        **kwargs: Any,
    ) -> ChatResult:
        seen = self.capture.setdefault("agent_calls", [])
        seen.append(list(messages))
        is_followup = any(
            "no verified ui selectors" in str(m.content).lower()
            for m in messages
            if m.type == "human"
        )
        if is_followup:
            followup_calls = self.capture.setdefault("followup_calls", 0) + 1
            self.capture["followup_calls"] = followup_calls
            if self.loop_on_followup:
                msg = AIMessage(
                    content="",
                    tool_calls=[{"id": f"loop-{followup_calls}", "name": "ls", "args": {"path": "/"}}],
                )
                return ChatResult(generations=[ChatGeneration(message=msg)])
        msg = self.tool_replies.pop(0) if self.tool_replies else AIMessage(content="Search complete.")
        return ChatResult(generations=[ChatGeneration(message=msg)])

    def bind_tools(self, tools: Any, **kwargs: Any) -> _FakeInvestigateModel:
        return self

    def with_structured_output(self, schema: type[Any], **kwargs: Any) -> Any:
        outputs = self.structured_summaries
        capture = self.capture

        class _Structured:
            def invoke(self, messages: list[Any]) -> Any:
                capture.setdefault("structured_calls", []).append((schema.__name__, list(messages)))
                return outputs.pop(0)

        return _Structured()

    @property
    def _llm_type(self) -> str:
        return "fake-investigate-boundaries"


def _make_state(run_id: str) -> dict[str, Any]:
    state = create_initial_state(BugReportInput(text="Submitting signup form shows an error"), run_id=run_id)
    state["intent"] = BugIntent(
        page="/signup",
        expected_behavior="Valid form submission shows confirmation message.",
        actual_behavior="Submission stays stuck or shows unexpected error.",
        possible_failure="Client handler or API endpoint rejects request.",
        missing_info=[],
    )
    return state


def test_investigate_loads_docs_feature_map_with_path_and_logs_it(tmp_path: Path) -> None:
    """Feature map under docs/feature_map.md is discovered, logged, and passed with path."""
    docs_dir = tmp_path / "docs"
    docs_dir.mkdir()
    (docs_dir / "feature_map.md").write_text("# Map\n- Signup: src/pages/Signup.tsx\n", encoding="utf-8")

    log_path = tmp_path / "events.jsonl"
    logger = EventLogger(log_path)
    model = _FakeInvestigateModel(
        tool_replies=[AIMessage(content="Inspected Signup.tsx.")],
        structured_summaries=[
            InvestigationSummary(
                findings=InvestigationFindings(
                    guilty_files=["src/pages/Signup.tsx"],
                    route="/signup",
                    selectors=["button[type='submit']"],
                    repro_hypothesis="Submit form on /signup.",
                ),
                reason="Located form handler.",
            )
        ],
    )

    result = run_investigate(_make_state("run-docs-fm"), tmp_path, model=model, logger=logger)
    assert result.status == RunStatus.COMPLETE
    assert result.proceed_to_reproduce is True

    first_human = next(m for m in model.capture["agent_calls"][0] if m.type == "human")
    assert "docs/feature_map.md" in str(first_human.content)
    assert "Signup: src/pages/Signup.tsx" in str(first_human.content)

    records = [json.loads(line) for line in log_path.read_text(encoding="utf-8").splitlines()]
    started = next(r for r in records if r["event"] == EventType.STAGE_STARTED.value)
    assert started["stage"] == StageName.INVESTIGATE.value
    assert started["payload"]["has_feature_map"] is True
    assert started["payload"]["feature_map_path"] == "docs/feature_map.md"


def test_investigate_persists_feature_map_draft_when_map_missing(tmp_path: Path) -> None:
    """Missing feature map logs None path and persists summary.feature_map_draft in scratchpad."""
    log_path = tmp_path / "events.jsonl"
    logger = EventLogger(log_path)
    draft = "# Feature Map Draft\n- Signup: src/Signup.tsx -> /api/signup\n"
    state = _make_state("run-draft")
    model = _FakeInvestigateModel(
        tool_replies=[AIMessage(content="No feature map found; drafted one.")],
        structured_summaries=[
            InvestigationSummary(
                findings=InvestigationFindings(
                    guilty_files=["src/Signup.tsx"],
                    route="/signup",
                    selectors=["#signup-submit"],
                    repro_hypothesis="Click #signup-submit after entering valid email.",
                ),
                reason="Found form in src/Signup.tsx.",
                feature_map_draft=draft,
            )
        ],
    )

    result = run_investigate(state, tmp_path, model=model, logger=logger)
    assert result.status == RunStatus.COMPLETE
    assert state["scratchpad"]["feature_map_draft"] == draft

    records = [json.loads(line) for line in log_path.read_text(encoding="utf-8").splitlines()]
    started = next(r for r in records if r["event"] == EventType.STAGE_STARTED.value)
    assert started["payload"]["has_feature_map"] is False
    assert started["payload"]["feature_map_path"] is None


def test_investigate_retries_once_for_ui_selectors_and_proceeds(tmp_path: Path) -> None:
    """UI bug with empty selectors triggers exactly 1 follow-up pass and preserves draft."""
    draft = "# Draft Map\n- Signup form\n"
    boundary = BoundaryCrossing(
        boundary=BoundaryType.CLIENT_TO_BACKEND,
        component="POST /api/signup",
        test_mode_hint="Use seeded local server",
        blocking_signal="HTTP 400 validation banner",
    )
    state = _make_state("run-ui-retry-ok")
    model = _FakeInvestigateModel(
        tool_replies=[
            AIMessage(content="Found API route only."),
            AIMessage(content="Found form selectors and boundary."),
        ],
        structured_summaries=[
            InvestigationSummary(
                findings=InvestigationFindings(
                    guilty_files=["src/api/signup.ts"],
                    route="/signup",
                    selectors=[],
                    is_ui_bug=True,
                    repro_hypothesis="Submit signup form.",
                ),
                reason="Found backend handler first.",
                feature_map_draft=draft,
            ),
            InvestigationSummary(
                findings=InvestigationFindings(
                    guilty_files=["src/pages/Signup.tsx", "src/api/signup.ts"],
                    route="/signup",
                    selectors=["form#signup-form", "button[data-testid='submit-signup']"],
                    form_fields=["input[name='email']", "input[name='name']"],
                    boundaries_crossed=[boundary],
                    is_ui_bug=True,
                    repro_hypothesis="Fill email and name, then click submit-signup.",
                ),
                reason="Verified UI selectors and API boundary.",
                feature_map_draft=None,
            ),
        ],
    )

    result = run_investigate(state, tmp_path, model=model)
    assert result.status == RunStatus.COMPLETE
    assert result.proceed_to_reproduce is True
    assert model.capture["followup_calls"] == 1
    assert len(model.capture["structured_calls"]) == 2
    assert result.summary.findings is not None
    assert result.summary.findings.selectors == [
        "form#signup-form",
        "button[data-testid='submit-signup']",
    ]
    assert result.summary.findings.form_fields == ["input[name='email']", "input[name='name']"]
    assert result.summary.findings.boundaries_crossed == [boundary]
    assert result.summary.feature_map_draft == draft
    assert state["scratchpad"]["feature_map_draft"] == draft


def test_investigate_escalates_when_ui_selectors_still_empty_after_retry(tmp_path: Path) -> None:
    """UI bug still lacking selectors after 1 follow-up escalates with clear reason."""
    state = _make_state("run-ui-retry-empty")
    model = _FakeInvestigateModel(
        tool_replies=[
            AIMessage(content="Found backend file."),
            AIMessage(content="Still no verified UI selectors."),
        ],
        structured_summaries=[
            InvestigationSummary(
                findings=InvestigationFindings(
                    guilty_files=["src/api/signup.ts"],
                    route="/signup",
                    selectors=[],
                    is_ui_bug=True,
                    repro_hypothesis="Submit form.",
                ),
                reason="Only backend file located.",
            ),
            InvestigationSummary(
                findings=InvestigationFindings(
                    guilty_files=["src/api/signup.ts"],
                    route="/signup",
                    selectors=[],
                    is_ui_bug=True,
                    repro_hypothesis="Submit form.",
                ),
                reason="No component selectors matched.",
            ),
        ],
    )

    result = run_investigate(state, tmp_path, model=model)
    assert result.status == RunStatus.ESCALATED
    assert result.proceed_to_reproduce is False
    assert model.capture["followup_calls"] == 1
    assert len(model.capture["structured_calls"]) == 2
    assert "no verified ui selectors" in result.summary.reason.lower()
    assert "blind reproduction" in result.summary.reason.lower()


def test_investigate_allows_non_ui_bug_without_selectors_or_retry(tmp_path: Path) -> None:
    """Non-UI bugs with guilty_files and empty selectors pass Gate 2A without follow-up."""
    state = _make_state("run-non-ui")
    model = _FakeInvestigateModel(
        tool_replies=[AIMessage(content="Found CLI parser bug.")],
        structured_summaries=[
            InvestigationSummary(
                findings=InvestigationFindings(
                    guilty_files=["src/cli/export.py"],
                    route="/",
                    selectors=[],
                    is_ui_bug=False,
                    repro_hypothesis="Invoke export job with empty batch.",
                ),
                reason="Backend batch job bug.",
            )
        ],
    )

    result = run_investigate(state, tmp_path, model=model)
    assert result.status == RunStatus.COMPLETE
    assert result.proceed_to_reproduce is True
    assert model.capture.get("followup_calls", 0) == 0
    assert len(model.capture["structured_calls"]) == 1


def test_investigate_handles_recursion_error_during_ui_followup(tmp_path: Path) -> None:
    """GraphRecursionError during the follow-up pass escalates cleanly instead of crashing."""
    draft = "# Draft Map\n- api/signup.ts\n"
    state = _make_state("run-ui-retry-recursion")
    model = _FakeInvestigateModel(
        tool_replies=[AIMessage(content="Found server handler.")],
        structured_summaries=[
            InvestigationSummary(
                findings=InvestigationFindings(
                    guilty_files=["src/api/signup.ts"],
                    route="/signup",
                    selectors=[],
                    is_ui_bug=True,
                    repro_hypothesis="Submit form.",
                ),
                reason="Located server handler only.",
                feature_map_draft=draft,
            )
        ],
        loop_on_followup=True,
    )

    result = run_investigate(state, tmp_path, model=model, max_turns=2)
    assert result.status == RunStatus.ESCALATED
    assert result.proceed_to_reproduce is False
    assert state["status"] == RunStatus.ESCALATED
    assert state["scratchpad"]["feature_map_draft"] == draft
    assert "recursion limit" in result.summary.reason.lower()
    assert "no verified ui selectors" in result.summary.reason.lower()
