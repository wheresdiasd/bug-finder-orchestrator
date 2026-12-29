"""Classify stage: decide whether a failed page step is the bug the user reported."""

from __future__ import annotations

from typing import Any

from langsmith import traceable

from src.orchestrator.event_logger import EventLogger
from src.orchestrator.gates import Stage2Result
from src.orchestrator.models import ExternalCallError, get_model, invoke_structured
from src.orchestrator.prompt_registry import load_prompt, stamp_prompt_metadata
from src.orchestrator.schemas import EventType, RunStatus, StageName
from src.orchestrator.stage2_prompts import build_classify_diagnosis_messages
from src.orchestrator.stage2_schemas import DiagnosticReport, WayResult
from src.orchestrator.state import SharedState
from src.sandbox.results import ReproOutcome

PROMPT_ID = "classify_bug_diagnosis"


def _log(logger: EventLogger | None, run_id: str, event: EventType, payload: dict[str, Any]) -> None:
    if logger is not None:
        logger.log(run_id, StageName.CLASSIFY, event, payload)


@traceable(name="stage2_classify", run_type="chain")
def run_classify(
    state: SharedState,
    ways: list[WayResult],
    feature_map: str = "",
    model: Any = None,
    logger: EventLogger | None = None,
    prompt_version: str | None = None,
) -> Stage2Result:
    """Judge a failed step against the report. Any other result is a fact, so no model is asked."""
    result = Stage2Result(ways=ways)
    intent, shown, run_id = state.get("intent"), result.shown, state["run_id"]
    if intent is None or shown is None:
        raise ValueError("Classify stage requires the intent and at least one tried way in.")
    prompt = load_prompt(PROMPT_ID, version=prompt_version)
    prompt_meta = stamp_prompt_metadata(prompt)
    _log(logger, run_id, EventType.STAGE_STARTED, {"repro_outcome": shown.proof.outcome.value, **prompt_meta})

    if shown.proof.outcome == ReproOutcome.ASSERTION_FAILED:
        try:
            diagnosis = invoke_structured(
                model or get_model(StageName.CLASSIFY),
                DiagnosticReport,
                build_classify_diagnosis_messages(
                    prompt.body, state["report"].text, intent, feature_map, result.tried, shown
                ),
            )
        except Exception as exc:
            state["status"] = RunStatus.FAILED
            error_type = exc.error_type if isinstance(exc, ExternalCallError) else type(exc).__name__
            _log(logger, run_id, EventType.STAGE_FAILED, {"error_type": error_type, "error": str(exc)})
            raise
        result = Stage2Result(ways=ways, diagnosis=diagnosis)

    _log(logger, run_id, EventType.STAGE_COMPLETED, result.model_dump(mode="json"))
    return result
