"""Classify stage: decide whether a failed page step is the bug the user reported."""

from __future__ import annotations


from langchain_core.language_models import BaseChatModel

from src.orchestrator.event_logger import EventLogger, failure_logged, log_stage
from src.orchestrator.gates import RunResult
from src.orchestrator.models import ask, get_model, resolve_model_name
from src.orchestrator.prompt_registry import load_prompt, stamp_prompt_metadata
from src.orchestrator.schemas import EventType, StageName
from src.orchestrator.stage2_prompts import build_failure_opinion_messages
from src.orchestrator.stage2_schemas import Attempt, FailureOpinion
from src.orchestrator.state import SharedState, start_step, track_stage
from src.orchestrator.tracing import traced
from src.sandbox.results import AttemptOutcome

PROMPT_ID = "classify_bug_diagnosis"


@traced("stage2_classify", "chain")
def run_classify(
    state: SharedState,
    ways: list[Attempt],
    feature_map: str = "",
    model: BaseChatModel | None = None,
    logger: EventLogger | None = None,
    prompt_version: str | None = None,
) -> RunResult:
    """Judge a failed step against the report. Any other result is a fact, so no model is asked."""
    # Set before the prompt loads, so a crash anywhere in this stage names it.
    with track_stage(state, StageName.CLASSIFY):
        result = RunResult(ways=ways)
        summary, shown, run_id, stage = state.get("summary"), result.shown, state["run_id"], StageName.CLASSIFY
        if summary is None or shown is None:
            raise ValueError("Classify stage requires the summary and at least one tried way in.")
        prompt = load_prompt(PROMPT_ID, version=prompt_version)
        start_step(state, stage, prompt, resolve_model_name(stage))
        prompt_meta = stamp_prompt_metadata(prompt)
        log_stage(logger, run_id, stage, EventType.STAGE_STARTED, {"repro_outcome": shown.record.outcome.value, **prompt_meta})

        if shown.record.outcome == AttemptOutcome.ASSERTION_FAILED:
            with failure_logged(state, logger, stage):
                opinion = ask(
                    model or get_model(StageName.CLASSIFY),
                    FailureOpinion,
                    build_failure_opinion_messages(
                        prompt.body, state["report"].text, summary, feature_map, result.tried, shown
                    ),
                    who="Classify stage",
                )
            result = RunResult(ways=ways, opinion=opinion)

        log_stage(logger, run_id, stage, EventType.STAGE_COMPLETED, result.model_dump(mode="json"))
        return result
