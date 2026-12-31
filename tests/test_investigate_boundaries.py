"""Unit tests for what the code search sends to the model."""

from __future__ import annotations

from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from src.orchestrator.investigate import _compact_messages_for_summary
from src.orchestrator.schemas import ReportSummary
from src.orchestrator.stage2_prompts import build_investigate_user_message
from src.orchestrator.stage2_schemas import Attempt, FailureOpinion
from src.sandbox.results import AttemptOutcome, BrowserRecord


def test_compact_messages_for_summary_trims_tool_outputs_and_preserves_reasoning() -> None:
    """Oversized ToolMessages are compacted while HumanMessage and AIMessage findings stay intact."""
    summary_msg = HumanMessage(content="ReportSummary: signup form fails on submit.")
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
        [summary_msg, tool_old, tool_list, tool_recent, ai_reasoning],
        max_tool_chars=500,
        max_total_chars=1500,
    )

    assert len(compacted) == 5
    assert compacted[0].content == summary_msg.content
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


def test_the_search_is_told_what_failed_and_where_paths_start() -> None:
    """Models otherwise invent a root such as /workspace and run out of search turns."""
    summary = ReportSummary(page="/", expected_behavior="works", actual_behavior="fails", possible_failure="unknown")
    record = BrowserRecord(
        outcome=AttemptOutcome.ASSERTION_FAILED, exit_code=1, error="Locator hidden", repro_script_path="r.py", artifacts_dir="a",
        console_errors=[{"type": "error", "text": "open is not a function"}],
    )
    shown = Attempt(label="header", steps=["click menu", "see panel"], failed_step=1, script="", record=record)
    judged = FailureOpinion(problem_match="same_problem", triage_tag="ui_functional", confidence=1, evidence_summary="PANEL HIDDEN")
    text = build_investigate_user_message(summary, shown, judged, [shown.describe()], max_turns=8).content
    for part in ("repository root, which is `/`", "FAILED at 'see panel'", "Locator hidden", "open is not a function", "PANEL HIDDEN"):
        assert part in text
