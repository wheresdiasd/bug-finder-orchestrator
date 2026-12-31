"""Stage 1: validate inputs, summarize the report, and route."""

from langchain_core.language_models import BaseChatModel

from src.orchestrator.event_logger import EventLogger, failure_logged, log_stage
from src.orchestrator.gates import ReadingResult
from src.orchestrator.inputs import build_stage1_messages
from src.orchestrator.models import ask, get_model, resolve_model_name
from src.orchestrator.prompt_registry import load_prompt, stamp_prompt_metadata
from src.orchestrator.schemas import (
    ReportSummary, EventType, StageName,
)
from src.orchestrator.state import SharedState, start_step, track_stage
from src.orchestrator.tracing import traced

PROMPT_ID = "extract_bug_intent"


@traced("stage1_extract_intent", "chain")
def run_stage1(
    state: SharedState,
    model: BaseChatModel | None = None,
    logger: EventLogger | None = None,
    prompt_version: str | None = None,
) -> ReadingResult:
    """Validate input, extract ReportSummary, and log completion or failure."""
    # Set before the prompt loads, so a crash anywhere in this stage names it.
    with track_stage(state, StageName.EXTRACT_INTENT):
        report = state["report"]
        has_image = bool(report.image_path)
        prompt = load_prompt(PROMPT_ID, version=prompt_version)
        prompt_meta = stamp_prompt_metadata(prompt)
        stage, run_id = StageName.EXTRACT_INTENT, state["run_id"]
        start_step(state, stage, prompt, resolve_model_name(stage, has_image=has_image))
        log_stage(logger, run_id, stage, EventType.STAGE_STARTED, {"has_image": has_image, **prompt_meta})

        with failure_logged(state, logger, stage):
            messages = build_stage1_messages(prompt.body, report)
            llm = model or get_model(StageName.EXTRACT_INTENT, has_image=has_image)
            summary = ask(llm, ReportSummary, messages, who="Stage 1 model")

        result = ReadingResult(summary=summary)
        state["summary"] = summary
        state["status"] = result.status

        log_stage(logger, run_id, stage, EventType.STAGE_COMPLETED, result.model_dump(mode="json"))
        return result
