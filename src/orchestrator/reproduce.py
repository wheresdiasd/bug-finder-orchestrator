"""Reproduce stage: execute declarative Playwright ReproPlan and save proof."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Callable

from src.orchestrator.event_logger import EventLogger
from src.orchestrator.models import get_model
from src.orchestrator.repro_exec import execute_repro_with_retries
from src.orchestrator.schemas import EventType, RunStatus, StageName
from src.orchestrator.stage2_schemas import InvestigationSummary
from src.orchestrator.state import SharedState
from src.sandbox.runner import run_repro


def _log(logger: EventLogger | None, run_id: str, event: EventType, payload: dict[str, Any]) -> None:
    if logger is not None:
        logger.log(run_id, StageName.REPRODUCE, event, payload)


def run_reproduce(
    state: SharedState,
    target_url: str,
    artifacts_dir: str | Path,
    model: Any = None,
    logger: EventLogger | None = None,
    max_retries: int = 2,
    runner_fn: Callable[..., dict[str, Any]] = run_repro,
) -> dict[str, Any]:
    """Run Playwright reproduction from state['scratchpad']['investigation'] and log proof."""
    intent = state.get("intent")
    raw_inv = state["scratchpad"].get("investigation")
    if intent is None or raw_inv is None:
        raise ValueError("Reproduce stage requires state['intent'] and state['scratchpad']['investigation'].")

    investigation = InvestigationSummary.model_validate(raw_inv)
    run_id = state["run_id"]
    _log(logger, run_id, EventType.STAGE_STARTED, {"target_url": target_url})

    try:
        llm = model or get_model(StageName.REPRODUCE)
        proof = execute_repro_with_retries(
            intent, investigation, target_url, artifacts_dir, llm,
            max_retries=max_retries, runner_fn=runner_fn,
        )
    except Exception as exc:
        state["status"] = RunStatus.FAILED
        _log(logger, run_id, EventType.STAGE_FAILED, {"error_type": type(exc).__name__, "error": str(exc)})
        raise

    state["scratchpad"]["repro_proof"] = proof
    _log(logger, run_id, EventType.STAGE_COMPLETED, {
        "outcome": proof["outcome"], "attempts": proof.get("attempts", 1), "repro_plan_path": proof.get("repro_plan_path"),
    })
    return proof
