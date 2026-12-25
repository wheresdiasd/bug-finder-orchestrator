"""Unit tests for boundary-aware investigation wiring and Gate 2A UI selector rules."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult

from src.orchestrator.event_logger import EventLogger
from src.orchestrator.investigate import _compact_messages_for_summary, run_investigate
from src.orchestrator.stage2_prompts import build_investigate_user_message
from src.orchestrator.schemas import BugIntent, BugReportInput, EventType, RunStatus, StageName
from src.orchestrator.stage2_schemas import BoundaryCrossing, InvestigationFindings, InvestigationSummary
from src.orchestrator.state import create_initial_state
from src.sandbox.results import BoundaryType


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
    """Feature map and arch doc live in static SystemMessage prefix, not duplicated in HumanMessage."""
    docs_dir = tmp_path / "docs"
    docs_dir.mkdir()
    (docs_dir / "ARCHITECTURE.md").write_text("# Arch\n- Web -> API\n", encoding="utf-8")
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

    first_call = model.capture["agent_calls"][0]
    first_system = next(m for m in first_call if m.type == "system")
    first_human = next(m for m in first_call if m.type == "human")
    sys_text = str(first_system.content)
    human_text = str(first_human.content)

    assert "docs/ARCHITECTURE.md" in sys_text
    assert "docs/feature_map.md" in sys_text
    assert "Signup: src/pages/Signup.tsx" in sys_text
    assert sys_text.index("docs/ARCHITECTURE.md") < sys_text.index("docs/feature_map.md")
    assert first_call.index(first_system) < first_call.index(first_human)
    assert "docs/feature_map.md" not in human_text
    assert "Signup: src/pages/Signup.tsx" not in human_text
    assert "BugIntent:" in human_text

    records = [json.loads(line) for line in log_path.read_text(encoding="utf-8").splitlines()]
    started = next(r for r in records if r["event"] == EventType.STAGE_STARTED.value)
    assert started["stage"] == StageName.INVESTIGATE.value
    assert started["payload"]["has_architecture_doc"] is True
    assert started["payload"]["architecture_doc_path"] == "docs/ARCHITECTURE.md"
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
    assert started["payload"]["has_architecture_doc"] is False
    assert started["payload"]["architecture_doc_path"] is None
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


def test_compact_messages_for_summary_trims_tool_outputs_and_preserves_reasoning() -> None:
    """Oversized ToolMessages are compacted while HumanMessage and AIMessage findings stay intact."""
    intent_msg = HumanMessage(content="BugIntent: signup form fails on submit.")
    ai_reasoning = AIMessage(
        content=(
            "Verified file src/pages/Signup.tsx selector button[data-testid='submit-signup'] "
            "and boundary client_to_backend -> POST /api/signup."
        )
    )
    tool_old = ToolMessage(content="A" * 2000, tool_call_id="tc-old", name="read_file")
    tool_list = ToolMessage(
        content=[{"type": "text", "text": "B" * 1600}],
        tool_call_id="tc-list",
        name="grep",
    )
    tool_recent = ToolMessage(content="C" * 900, tool_call_id="tc-recent", name="read_file")

    compacted = _compact_messages_for_summary(
        [intent_msg, tool_old, tool_list, tool_recent, ai_reasoning],
        max_tool_chars=500,
        max_total_chars=1500,
    )

    assert len(compacted) == 5
    assert compacted[0].content == intent_msg.content
    assert compacted[4].content == ai_reasoning.content
    assert "src/pages/Signup.tsx" in str(compacted[4].content)
    assert "button[data-testid='submit-signup']" in str(compacted[4].content)
    assert "client_to_backend" in str(compacted[4].content)

    # Oldest tool message trimmed to placeholder to honor max_total_chars.
    assert "compacted earlier read_file output id=tc-old" in str(compacted[1].content)
    # Oversized list-content tool message compacted with char count suffix or placeholder.
    assert "compacted" in str(compacted[2].content)
    # Tool call IDs stay preserved across compaction.
    assert compacted[1].tool_call_id == "tc-old"
    assert compacted[2].tool_call_id == "tc-list"
    assert compacted[3].tool_call_id == "tc-recent"
    total = sum(len(str(m.content)) for m in compacted)
    assert total <= 1500


def test_investigate_message_says_where_repository_paths_start() -> None:
    """Models otherwise invent a root such as /workspace and run out of search turns."""
    intent = BugIntent(
        page="/", expected_behavior="works", actual_behavior="fails", possible_failure="unknown", missing_info=[]
    )
    text = build_investigate_user_message(intent, max_turns=8).content
    assert "repository root, which is `/`" in text


def test_search_cut_off_by_step_limit_keeps_what_it_found(tmp_path: Path) -> None:
    """Running out of steps must not discard files already read, or the browser test never happens."""
    loop = [
        AIMessage(content="", tool_calls=[{"id": f"c{i}", "name": "ls", "args": {"path": "/"}}]) for i in range(30)
    ]
    model = _FakeInvestigateModel(
        tool_replies=loop,
        structured_summaries=[
            InvestigationSummary(
                findings=InvestigationFindings(
                    guilty_files=["src/Header.tsx"], route="/", selectors=["button.join"],
                    is_ui_bug=True, repro_hypothesis="Click join.",
                ),
                reason="Read the header.",
            )
        ],
    )
    result = run_investigate(_make_state("run-cut-off"), tmp_path, model=model, max_turns=2)
    assert result.proceed_to_reproduce is True
    assert "recursion limit" in result.summary.reason.lower()
    sent = model.capture["structured_calls"][0][1]
    answered = {m.tool_call_id for m in sent if m.type == "tool"}
    assert answered and all(c["id"] in answered for m in sent for c in getattr(m, "tool_calls", None) or [])
