"""Investigate stage: read-only Deep Agents repo search and Gate 2A lead check."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from langchain_core.messages import HumanMessage, ToolMessage
from langgraph.errors import GraphRecursionError
from langsmith import traceable

from src.orchestrator.event_logger import EventLogger
from src.orchestrator.models import get_model, structured_output
from src.orchestrator.prompt_registry import load_prompt, stamp_prompt_metadata
from src.orchestrator.repo_agent import (
    build_investigate_system_prompt,
    create_repo_agent,
    load_architecture_doc_with_path,
    load_feature_map_with_path,
)
from src.orchestrator.schemas import EventType, RunStatus, StageName
from src.orchestrator.stage2_prompts import (
    INVESTIGATE_SUMMARIZE_INSTRUCTION,
    build_investigate_user_message,
)
from src.orchestrator.stage2_schemas import InvestigateResult, InvestigationSummary
from src.orchestrator.state import SharedState

PROMPT_ID = "investigate_codebase"

_UI_SELECTOR_RETRY_INSTRUCTION = (
    "Your previous findings identified a UI bug but returned no verified UI selectors. "
    "Run one targeted follow-up search in UI source files (not docs or README files) for "
    "verified UI entry-point selectors, form fields, and application boundaries crossed. "
    "Do not guess selectors; report only concrete selectors verified in the codebase."
)
_MISSING_UI_SELECTORS_NOTE = (
    "Skipped blind reproduction because no verified UI selectors were found for this UI bug."
)


def _log(logger: EventLogger | None, run_id: str, event: EventType, payload: dict[str, Any]) -> None:
    if logger is not None:
        logger.log(run_id, StageName.INVESTIGATE, event, payload)


def _has_verified_selectors(summary: InvestigationSummary) -> bool:
    findings = summary.findings
    return findings is not None and any(s.strip() for s in findings.selectors)


def _has_actionable_findings(summary: InvestigationSummary) -> bool:
    """Return True when investigation findings satisfy Gate 2A."""
    findings = summary.findings
    if findings is None:
        return False
    if findings.is_ui_bug:
        return _has_verified_selectors(summary)
    return bool(findings.guilty_files or findings.selectors)


def _message_content_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(
            item["text"] if isinstance(item, dict) and isinstance(item.get("text"), str) else str(item)
            for item in content
        )
    return str(content)


def _replace_tool_content(msg: Any, new_content: str) -> Any:
    if hasattr(msg, "model_copy"):
        return msg.model_copy(update={"content": new_content})
    return ToolMessage(
        content=new_content,
        tool_call_id=getattr(msg, "tool_call_id", "unknown"),
        name=getattr(msg, "name", None),
    )


def _compact_messages_for_summary(
    messages: list[Any],
    *,
    max_tool_chars: int = 1200,
    max_total_chars: int = 24_000,
) -> list[Any]:
    """Compact oversized ToolMessage payloads while preserving HumanMessage and AIMessage content."""
    compacted: list[Any] = []
    tool_indices: list[int] = []
    lengths: list[int] = []

    for idx, msg in enumerate(messages):
        is_tool = isinstance(msg, ToolMessage) or getattr(msg, "type", None) == "tool"
        text = _message_content_text(getattr(msg, "content", ""))
        if is_tool:
            tool_indices.append(idx)
            if len(text) > max_tool_chars:
                text = f"{text[:max_tool_chars]}\n...[compacted {len(text) - max_tool_chars} chars]"
                msg = _replace_tool_content(msg, text)
        compacted.append(msg)
        lengths.append(len(text))

    total_chars = sum(lengths)
    if total_chars > max_total_chars:
        for idx in tool_indices:
            if total_chars <= max_total_chars:
                break
            msg = compacted[idx]
            tool_name = getattr(msg, "name", None) or "tool"
            tool_id = getattr(msg, "tool_call_id", None) or "unknown"
            placeholder = f"[compacted earlier {tool_name} output id={tool_id}]"
            if len(placeholder) < lengths[idx]:
                compacted[idx] = _replace_tool_content(msg, placeholder)
                total_chars -= lengths[idx] - len(placeholder)
                lengths[idx] = len(placeholder)

    return compacted


def _summarize(llm: Any, messages: list[Any]) -> InvestigationSummary:
    compacted = _compact_messages_for_summary(messages)
    summary = structured_output(llm, InvestigationSummary).invoke(
        compacted + [HumanMessage(content=INVESTIGATE_SUMMARIZE_INSTRUCTION)]
    )
    if summary is None:
        raise RuntimeError("Investigate stage returned no structured InvestigationSummary.")
    return summary


def _search(agent: Any, messages: list[Any], recursion_limit: int) -> tuple[list[Any], bool]:
    """Run the search; return its messages and whether it was cut off by the step limit."""
    found = messages
    try:
        for step in agent.stream(
            {"messages": messages}, config={"recursion_limit": recursion_limit}, stream_mode="values"
        ):
            found = step["messages"]
    except GraphRecursionError:
        # A tool call that never got its answer is rejected by model providers.
        while found and getattr(found[-1], "tool_calls", None):
            found = found[:-1]
        return found, True
    return found, False


def _retry_for_ui_selectors(
    agent: Any,
    llm: Any,
    prior_messages: list[Any],
    prior_summary: InvestigationSummary,
    recursion_limit: int,
) -> InvestigationSummary:
    """Run one targeted follow-up search when a UI bug has no verified selectors."""
    try:
        retry_out = agent.invoke(
            {"messages": prior_messages + [HumanMessage(content=_UI_SELECTOR_RETRY_INSTRUCTION)]},
            config={"recursion_limit": recursion_limit},
        )
        retry_summary = _summarize(llm, retry_out["messages"])
    except GraphRecursionError:
        note = f"Follow-up UI selector search hit recursion limit ({recursion_limit})."
        reason = f"{prior_summary.reason.strip()} {note}".strip()
        return prior_summary.model_copy(update={"reason": reason})

    if (
        prior_summary.feature_map_draft
        and prior_summary.feature_map_draft.strip()
        and not (retry_summary.feature_map_draft and retry_summary.feature_map_draft.strip())
    ):
        retry_summary = retry_summary.model_copy(
            update={"feature_map_draft": prior_summary.feature_map_draft}
        )
    return retry_summary


@traceable(name="stage2_investigate", run_type="chain")
def run_investigate(
    state: SharedState,
    repo_root: str | Path,
    model: Any = None,
    logger: EventLogger | None = None,
    max_turns: int = 8,
    prompt_version: str | None = None,
) -> InvestigateResult:
    """Search repo_root read-only, handle recursion limits, and gate reproduction on leads."""
    intent = state.get("intent")
    if intent is None:
        raise ValueError("Investigate stage requires state['intent'] from Stage 1.")

    root = Path(repo_root).resolve()
    run_id = state["run_id"]
    recursion_limit = max(12, max_turns * 2 + 6)
    prompt = load_prompt(PROMPT_ID, version=prompt_version)
    prompt_meta = stamp_prompt_metadata(prompt)
    arch_text, arch_path = load_architecture_doc_with_path(root)
    fm_text, fm_path = load_feature_map_with_path(root)
    _log(logger, run_id, EventType.STAGE_STARTED, {
        "repo_root": str(root),
        "has_architecture_doc": bool(arch_path),
        "architecture_doc_path": arch_path,
        "has_feature_map": bool(fm_path),
        "feature_map_path": fm_path,
        **prompt_meta,
    })

    try:
        llm = model or get_model(StageName.INVESTIGATE)
        static_system_prompt = build_investigate_system_prompt(
            prompt.body,
            arch_doc=arch_text,
            arch_path=arch_path,
            feature_map=fm_text,
            feature_map_path=fm_path,
        )
        agent = create_repo_agent(root, llm, system_prompt=static_system_prompt, read_only=True)
        user_msg = build_investigate_user_message(intent, "", max_turns=max_turns)
        try:
            messages, cut_off = _search(agent, [user_msg], recursion_limit)
            if cut_off and not any(getattr(m, "type", None) == "tool" for m in messages):
                raise GraphRecursionError("The search ended before reading anything.")
            # A search that runs out of steps still knows which files it read, so use that.
            summary = _summarize(llm, messages)
            if cut_off:
                note = f"Repo search hit recursion limit ({recursion_limit}); this uses what it had found."
                summary = summary.model_copy(update={"reason": f"{summary.reason.strip()} {note}".strip()})
            elif (
                summary.findings is not None
                and summary.findings.is_ui_bug
                and not _has_verified_selectors(summary)
            ):
                summary = _retry_for_ui_selectors(
                    agent, llm, messages, summary, recursion_limit
                )
        except GraphRecursionError:
            summary = InvestigationSummary(
                findings=None,
                reason=f"Repo search hit recursion limit ({recursion_limit}) without conclusive findings.",
            )
    except Exception as exc:
        state["status"] = RunStatus.FAILED
        _log(logger, run_id, EventType.STAGE_FAILED, {"error_type": type(exc).__name__, "error": str(exc)})
        raise

    has_findings = _has_actionable_findings(summary)
    if (
        not has_findings
        and summary.findings is not None
        and summary.findings.is_ui_bug
        and not _has_verified_selectors(summary)
    ):
        reason = f"{summary.reason.strip()} {_MISSING_UI_SELECTORS_NOTE}".strip()
        summary = summary.model_copy(update={"reason": reason})

    status = RunStatus.COMPLETE if has_findings else RunStatus.ESCALATED
    result = InvestigateResult(status=status, proceed_to_reproduce=has_findings, summary=summary)
    state["scratchpad"]["investigation"] = summary.model_dump(mode="json")
    if summary.feature_map_draft and summary.feature_map_draft.strip():
        state["scratchpad"]["feature_map_draft"] = summary.feature_map_draft
    state["status"] = status
    _log(logger, run_id, EventType.STAGE_COMPLETED, result.model_dump(mode="json"))
    return result
