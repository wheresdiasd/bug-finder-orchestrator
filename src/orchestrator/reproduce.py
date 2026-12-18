"""Reproduce stage: generate Playwright repro.py and run it in a Docker sandbox."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Callable

from langsmith import traceable

from src.orchestrator.event_logger import EventLogger
from src.orchestrator.models import get_model
from src.orchestrator.prompt_registry import load_prompt, stamp_prompt_metadata
from src.orchestrator.repro_exec import execute_repro_with_retries
from src.orchestrator.schemas import EventType, RunStatus, StageName
from src.orchestrator.stage2_schemas import InvestigationSummary, ReproProof
from src.orchestrator.state import SharedState
from src.sandbox.docker_runner import run_in_docker

PROMPT_ID = "generate_repro_script"


def _log(logger: EventLogger | None, run_id: str, event: EventType, payload: dict[str, Any]) -> None:
    if logger is not None:
        logger.log(run_id, StageName.REPRODUCE, event, payload)


@traceable(name="stage2_reproduce", run_type="chain")
def run_reproduce(
    state: SharedState,
    target_url: str,
    artifacts_dir: str | Path,
    model: Any = None,
    logger: EventLogger | None = None,
    max_retries: int = 2,
    runner_fn: Callable[..., ReproProof] = run_in_docker,
    prompt_version: str | None = None,
) -> ReproProof:
    """Run containerized Playwright reproduction from investigation and persist ReproProof."""
    intent = state.get("intent")
    raw_inv = state["scratchpad"].get("investigation")
    if intent is None or raw_inv is None:
        raise ValueError("Reproduce stage requires state['intent'] and state['scratchpad']['investigation'].")

    investigation = InvestigationSummary.model_validate(raw_inv)
    run_id = state["run_id"]
    prompt = load_prompt(PROMPT_ID, version=prompt_version)
    prompt_meta = stamp_prompt_metadata(prompt)
    _log(logger, run_id, EventType.STAGE_STARTED, {"target_url": target_url, **prompt_meta})

    try:
        llm = model or get_model(StageName.REPRODUCE)
        proof = execute_repro_with_retries(
            intent, investigation, target_url, artifacts_dir, llm,
            max_retries=max_retries, runner_fn=runner_fn, system_prompt=prompt.body,
        )
    except Exception as exc:
        state["status"] = RunStatus.FAILED
        _log(logger, run_id, EventType.STAGE_FAILED, {"error_type": type(exc).__name__, "error": str(exc)})
        raise

    state["scratchpad"]["repro_proof"] = proof.model_dump(mode="json")
    _log(logger, run_id, EventType.STAGE_COMPLETED, {
        "outcome": proof.outcome.value,
        "exit_code": proof.exit_code,
        "attempt": proof.attempt,
        "repro_script_path": proof.repro_script_path,
    })
    return proof
