"""Investigate stage: read-only Deep Agents repo search and Gate 2A lead check."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from langchain_core.messages import HumanMessage
from langgraph.errors import GraphRecursionError
from langsmith import traceable

from src.orchestrator.event_logger import EventLogger
from src.orchestrator.models import get_model
from src.orchestrator.prompt_registry import load_prompt, stamp_prompt_metadata
from src.orchestrator.repo_agent import create_repo_agent, load_feature_map_with_path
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


def _summarize(llm: Any, messages: list[Any]) -> InvestigationSummary:
    summary = llm.with_structured_output(InvestigationSummary).invoke(
        messages + [HumanMessage(content=INVESTIGATE_SUMMARIZE_INSTRUCTION)]
    )
    if summary is None:
        raise RuntimeError("Investigate stage returned no structured InvestigationSummary.")
    return summary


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
    max_turns: int = 12,
    prompt_version: str | None = None,
) -> InvestigateResult:
    """Search repo_root read-only, handle recursion limits, and gate reproduction on leads."""
    intent = state.get("intent")
    if intent is None:
        raise ValueError("Investigate stage requires state['intent'] from Stage 1.")

    root = Path(repo_root).resolve()
    run_id = state["run_id"]
    recursion_limit = max(12, max_turns * 4)
    prompt = load_prompt(PROMPT_ID, version=prompt_version)
    prompt_meta = stamp_prompt_metadata(prompt)
    fm_text, fm_path = load_feature_map_with_path(root)
    _log(logger, run_id, EventType.STAGE_STARTED, {
        "repo_root": str(root),
        "has_feature_map": bool(fm_path),
        "feature_map_path": fm_path,
        **prompt_meta,
    })

    try:
        llm = model or get_model(StageName.INVESTIGATE)
        agent = create_repo_agent(root, llm, system_prompt=prompt.body, read_only=True)
        user_msg = build_investigate_user_message(intent, fm_text, feature_map_path=fm_path)
        try:
            agent_out = agent.invoke({"messages": [user_msg]}, config={"recursion_limit": recursion_limit})
            summary = _summarize(llm, agent_out["messages"])
            if (
                summary.findings is not None
                and summary.findings.is_ui_bug
                and not _has_verified_selectors(summary)
            ):
                summary = _retry_for_ui_selectors(
                    agent, llm, agent_out["messages"], summary, recursion_limit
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
