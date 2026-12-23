"""Classify stage: produce DiagnosticReport from ReproProof and enforce Gate 2B."""

from __future__ import annotations

from typing import Any

from langsmith import traceable

from src.orchestrator.event_logger import EventLogger
from src.orchestrator.models import get_model, structured_output
from src.orchestrator.prompt_registry import load_prompt, stamp_prompt_metadata
from src.orchestrator.schemas import EventType, RunStatus, StageName
from src.orchestrator.stage2_prompts import build_classify_diagnosis_messages
from src.orchestrator.stage2_schemas import (
    BoundaryType,
    DiagnosticReport,
    InvestigationSummary,
    ReproOutcome,
    ReproProof,
    Stage2Result,
    TriageTag,
)
from src.orchestrator.state import SharedState

CODE_BUG_TAGS = frozenset({TriageTag.UI_FUNCTIONAL, TriageTag.DATA_STATE, TriageTag.CONFIG_ENV})
MIN_CONFIDENCE = 0.6
PROMPT_ID = "classify_bug_diagnosis"


def _log(logger: EventLogger | None, run_id: str, event: EventType, payload: dict[str, Any]) -> None:
    if logger is not None:
        logger.log(run_id, StageName.CLASSIFY, event, payload)


@traceable(name="stage2_classify", run_type="chain")
def run_classify(
    state: SharedState,
    model: Any = None,
    logger: EventLogger | None = None,
    prompt_version: str | None = None,
) -> Stage2Result:
    """Classify the bug from investigation and ReproProof, enforcing deterministic Gate 2B."""
    intent = state.get("intent")
    raw_inv = state["scratchpad"].get("investigation")
    raw_proof = state["scratchpad"].get("repro_proof")
    if intent is None or raw_inv is None or raw_proof is None:
        raise ValueError("Classify stage requires intent, investigation, and repro_proof in state.")

    investigation = InvestigationSummary.model_validate(raw_inv)
    proof = ReproProof.model_validate(raw_proof)
    run_id = state["run_id"]
    prompt = load_prompt(PROMPT_ID, version=prompt_version)
    prompt_meta = stamp_prompt_metadata(prompt)
    _log(logger, run_id, EventType.STAGE_STARTED, {"repro_outcome": proof.outcome.value, **prompt_meta})

    try:
        llm = model or get_model(StageName.CLASSIFY)
        diagnosis = structured_output(llm, DiagnosticReport).invoke(
            build_classify_diagnosis_messages(prompt.body, intent, investigation, proof)
        )
        if diagnosis is None:
            raise RuntimeError("Classify stage returned no structured DiagnosticReport.")
        diagnosis.repro_script_path = diagnosis.repro_script_path or proof.repro_script_path
    except Exception as exc:
        state["status"] = RunStatus.FAILED
        _log(logger, run_id, EventType.STAGE_FAILED, {"error_type": type(exc).__name__, "error": str(exc)})
        raise

    if proof.outcome != ReproOutcome.ASSERTION_FAILED:
        diagnosis.reproduced = False

    if proof.outcome == ReproOutcome.BOUNDARY_BLOCKED:
        diagnosis.reproduced = False
        if proof.blocking_boundary == BoundaryType.APP_TO_THIRD_PARTY:
            diagnosis.triage_tag = TriageTag.INFRA_DEPENDENCY
        elif proof.blocking_boundary == BoundaryType.APP_TO_ENVIRONMENT:
            diagnosis.triage_tag = TriageTag.CONFIG_ENV
        elif diagnosis.triage_tag not in (TriageTag.INFRA_DEPENDENCY, TriageTag.CONFIG_ENV):
            diagnosis.triage_tag = TriageTag.CONFIG_ENV

    proceed = (
        proof.outcome == ReproOutcome.ASSERTION_FAILED
        and diagnosis.reproduced
        and diagnosis.triage_tag in CODE_BUG_TAGS
        and diagnosis.confidence >= MIN_CONFIDENCE
    )
    status = RunStatus.COMPLETE if proceed else RunStatus.ESCALATED
    result = Stage2Result(status=status, proceed_to_stage3=proceed, diagnosis=diagnosis)
    state["diagnosis"] = diagnosis.model_dump(mode="json")
    state["status"] = status
    _log(logger, run_id, EventType.STAGE_COMPLETED, result.model_dump(mode="json"))
    return result
