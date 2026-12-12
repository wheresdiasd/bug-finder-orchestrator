"""Stage 2: find guilty files, reproduce in Playwright, and classify from proof."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Callable

from src.orchestrator.event_logger import EventLogger
from src.orchestrator.models import get_model
from src.orchestrator.repo_tools import find_guilty_files
from src.orchestrator.repro_exec import execute_repro_with_retries
from src.orchestrator.schemas import EventType, RunStatus, StageName
from src.orchestrator.stage2_prompts import build_step_c_messages
from src.orchestrator.stage2_schemas import DiagnosticReport, Stage2Result, TriageTag
from src.orchestrator.state import SharedState
from src.sandbox.runner import run_repro

CODE_BUG_TAGS = frozenset({TriageTag.UI_FUNCTIONAL, TriageTag.DATA_STATE, TriageTag.CONFIG_ENV})
MIN_CONFIDENCE = 0.6


def _log(logger: EventLogger | None, run_id: str, event: EventType, payload: dict[str, Any]) -> None:
    if logger is not None:
        logger.log(run_id, StageName.REPRO_CLASSIFY, event, payload)


def run_stage2(
    state: SharedState,
    repo_root: str | Path,
    target_url: str,
    artifacts_dir: str | Path,
    model: Any = None,
    logger: EventLogger | None = None,
    max_search_turns: int = 6,
    max_repro_retries: int = 2,
    runner_fn: Callable[..., dict[str, Any]] = run_repro,
) -> Stage2Result:
    """Run Steps A -> B -> C, apply Gate 2, update SharedState, and log lifecycle events."""
    intent = state.get("intent")
    if intent is None:
        raise ValueError("Stage 2 requires state['intent'] from Stage 1.")

    root = Path(repo_root).resolve()
    run_id = state["run_id"]
    _log(logger, run_id, EventType.STAGE_STARTED, {
        "repo_root": str(root), "target_url": target_url, "has_feature_map": (root / "feature_map.md").is_file(),
    })

    try:
        llm = model or get_model(StageName.REPRO_CLASSIFY)
        investigation = find_guilty_files(intent, root, llm, max_turns=max_search_turns)
        proof = execute_repro_with_retries(
            intent, investigation, target_url, artifacts_dir, llm,
            max_retries=max_repro_retries, runner_fn=runner_fn,
        )
        diagnosis = llm.with_structured_output(DiagnosticReport).invoke(
            build_step_c_messages(intent, investigation, proof)
        )
        if diagnosis is None:
            raise RuntimeError("Stage 2 Step C returned no structured DiagnosticReport.")
        diagnosis.repro_plan_path = diagnosis.repro_plan_path or proof.get("repro_plan_path")
    except Exception as exc:
        state["status"] = RunStatus.FAILED
        _log(logger, run_id, EventType.STAGE_FAILED, {"error_type": type(exc).__name__, "error": str(exc)})
        raise

    proceed = diagnosis.reproduced and diagnosis.triage_tag in CODE_BUG_TAGS and diagnosis.confidence >= MIN_CONFIDENCE
    status = RunStatus.COMPLETE if proceed else RunStatus.ESCALATED
    result = Stage2Result(status=status, proceed_to_stage3=proceed, diagnosis=diagnosis)

    state["diagnosis"] = diagnosis.model_dump(mode="json")
    state["scratchpad"]["investigation"] = investigation.model_dump(mode="json")
    state["scratchpad"]["repro_proof"] = proof
    state["status"] = status
    _log(logger, run_id, EventType.STAGE_COMPLETED, result.model_dump(mode="json"))
    return result
