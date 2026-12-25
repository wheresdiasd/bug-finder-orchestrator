"""Reproduce stage: generate Playwright repro.py and run it in a Docker sandbox."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Callable

from langsmith import traceable

from src.orchestrator.event_logger import EventLogger
from src.orchestrator.gates import GateClosedError, InvestigateResult
from src.orchestrator.models import (
    get_model,
    get_reflect_model,
    get_stronger_repro_model,
    resolve_model_name,
)
from src.orchestrator.prompt_registry import load_prompt, stamp_prompt_metadata
from src.orchestrator.repro_exec import execute_repro_with_retries
from src.orchestrator.schemas import EventType, RunStatus, StageName
from src.orchestrator.stage2_schemas import InvestigationSummary, RetryAttemptRecord
from src.orchestrator.state import SharedState
from src.sandbox.docker_runner import run_in_docker
from src.sandbox.results import ReproProof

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
    reflect_prompt_version: str | None = None,
) -> ReproProof:
    """Run containerized Playwright reproduction from investigation and persist ReproProof."""
    intent = state.get("intent")
    raw_inv = state["scratchpad"].get("investigation")
    if intent is None or raw_inv is None:
        raise ValueError("Reproduce stage requires state['intent'] and state['scratchpad']['investigation'].")

    investigation = InvestigationSummary.model_validate(raw_inv)
    if not InvestigateResult(summary=investigation).proceed_to_reproduce:
        raise GateClosedError("Gate 2A stopped this run, so there is nothing to reproduce.")
    run_id = state["run_id"]
    prompt = load_prompt(PROMPT_ID, version=prompt_version)
    prompt_meta = stamp_prompt_metadata(prompt)
    _log(logger, run_id, EventType.STAGE_STARTED, {"target_url": target_url, **prompt_meta})

    def _record_history(history: list[RetryAttemptRecord]) -> None:
        serialized = [rec.model_dump(mode="json") for rec in history]
        state["repro_history"] = serialized
        state["scratchpad"]["repro_history"] = serialized

    try:
        if model is None:
            primary_model_name = resolve_model_name(StageName.REPRODUCE)
            llm = get_model(StageName.REPRODUCE)
            stronger = get_stronger_repro_model(primary_model_name)
            fallback_model, fallback_model_name = stronger if stronger is not None else (None, "")
            reflect_model = get_reflect_model(default_model=None)
        else:
            primary_model_name = getattr(model, "model_name", "") or ""
            llm = model
            fallback_model, fallback_model_name = None, ""
            reflect_model = model
        proof = execute_repro_with_retries(
            intent,
            investigation,
            target_url,
            artifacts_dir,
            llm,
            max_retries=max_retries,
            runner_fn=runner_fn,
            system_prompt=prompt.body,
            reflect_model=reflect_model,
            fallback_model=fallback_model,
            fallback_model_name=fallback_model_name,
            primary_model_name=primary_model_name,
            on_history=_record_history,
            reflect_prompt_version=reflect_prompt_version,
        )
    except Exception as exc:
        state["status"] = RunStatus.FAILED
        _log(logger, run_id, EventType.STAGE_FAILED, {"error_type": type(exc).__name__, "error": str(exc)})
        raise

    state["scratchpad"]["repro_proof"] = proof.model_dump(mode="json")
    completed_payload: dict[str, Any] = {
        "outcome": proof.outcome.value,
        "exit_code": proof.exit_code,
        "attempt": proof.attempt,
        "repro_script_path": proof.repro_script_path,
    }
    if proof.blocking_boundary is not None:
        completed_payload["blocking_boundary"] = proof.blocking_boundary.value
    _log(logger, run_id, EventType.STAGE_COMPLETED, completed_payload)
    return proof
