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
from src.orchestrator.repo_agent import create_repo_agent, load_feature_map
from src.orchestrator.schemas import EventType, RunStatus, StageName
from src.orchestrator.stage2_prompts import (
    INVESTIGATE_SUMMARIZE_INSTRUCTION,
    build_investigate_user_message,
)
from src.orchestrator.stage2_schemas import InvestigateResult, InvestigationSummary
from src.orchestrator.state import SharedState

PROMPT_ID = "investigate_codebase"


def _log(logger: EventLogger | None, run_id: str, event: EventType, payload: dict[str, Any]) -> None:
    if logger is not None:
        logger.log(run_id, StageName.INVESTIGATE, event, payload)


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
    _log(logger, run_id, EventType.STAGE_STARTED, {
        "repo_root": str(root), "has_feature_map": (root / "feature_map.md").is_file(), **prompt_meta,
    })

    try:
        llm = model or get_model(StageName.INVESTIGATE)
        agent = create_repo_agent(root, llm, system_prompt=prompt.body, read_only=True)
        user_msg = build_investigate_user_message(intent, load_feature_map(root))
        try:
            agent_out = agent.invoke({"messages": [user_msg]}, config={"recursion_limit": recursion_limit})
            summary = llm.with_structured_output(InvestigationSummary).invoke(
                agent_out["messages"] + [HumanMessage(content=INVESTIGATE_SUMMARIZE_INSTRUCTION)]
            )
            if summary is None:
                raise RuntimeError("Investigate stage returned no structured InvestigationSummary.")
        except GraphRecursionError:
            summary = InvestigationSummary(
                findings=None,
                reason=f"Repo search hit recursion limit ({recursion_limit}) without conclusive findings.",
            )
    except Exception as exc:
        state["status"] = RunStatus.FAILED
        _log(logger, run_id, EventType.STAGE_FAILED, {"error_type": type(exc).__name__, "error": str(exc)})
        raise

    findings = summary.findings
    has_findings = findings is not None and bool(findings.guilty_files or findings.selectors)
    status = RunStatus.COMPLETE if has_findings else RunStatus.ESCALATED
    result = InvestigateResult(status=status, proceed_to_reproduce=has_findings, summary=summary)
    state["scratchpad"]["investigation"] = summary.model_dump(mode="json")
    state["status"] = status
    _log(logger, run_id, EventType.STAGE_COMPLETED, result.model_dump(mode="json"))
    return result
