"""Classify stage: decide whether a failed page step is the bug the user reported."""

from __future__ import annotations

import traceback
from typing import Any

from langsmith import traceable

from src.orchestrator.event_logger import EventLogger, safe_error_text
from src.orchestrator.gates import Stage2Result
from src.orchestrator.models import get_model, structured_output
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
            diagnosis = structured_output(model or get_model(StageName.CLASSIFY), DiagnosticReport).invoke(
                build_classify_diagnosis_messages(
                    prompt.body, state["report"].text, intent, feature_map, result.tried, shown
                )
            )
            if diagnosis is None:
                raise RuntimeError("Classify stage returned no structured DiagnosticReport.")
        except Exception as exc:
            state["status"] = RunStatus.FAILED
            _log(logger, run_id, EventType.STAGE_FAILED, {
                "error_type": type(exc).__name__,
                "error": safe_error_text(exc),
                "traceback": "".join(traceback.format_exception(exc)),
            })
            raise
        result = Stage2Result(ways=ways, diagnosis=diagnosis)

    _log(logger, run_id, EventType.STAGE_COMPLETED, result.model_dump(mode="json"))
    return result
