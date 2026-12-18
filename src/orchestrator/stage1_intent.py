"""Stage 1: validate inputs, extract structured bug intent, and route."""

from typing import Any

from langsmith import traceable

from src.orchestrator.event_logger import EventLogger
from src.orchestrator.inputs import build_stage1_messages
from src.orchestrator.models import get_model
from src.orchestrator.schemas import (
    BugIntent, EventType, RunStatus, Stage1Result, StageName,
)
from src.orchestrator.state import SharedState

STAGE1_PROMPT = (
    "Determine whether the input is a software bug report (set is_bug_report=False "
    "for greetings, nonsense, or feature/styling requests like changing a logo color). "
    "Extract page, expected_behavior, actual_behavior, possible_failure "
    "(most likely failure hypothesis to probe in Stage 2 when details are vague), "
    "and missing_info. Leave missing_info empty only when full repro steps exist."
)


def _classify_stage1(intent: BugIntent) -> tuple[RunStatus, bool]:
    """Choose the Stage 1 status and whether to continue to Stage 2."""
    if not intent.is_bug_report:
        return RunStatus.NOT_A_BUG, False
    has_missing = any(item.strip() for item in intent.missing_info)
    status = RunStatus.EXPLORATORY_FALLBACK if has_missing else RunStatus.COMPLETE
    return status, True


@traceable(name="stage1_extract_intent", run_type="chain")
def run_stage1(
    state: SharedState, model: Any = None, logger: EventLogger | None = None
) -> Stage1Result:
    """Validate input, extract BugIntent, and log completion or failure."""
    report = state["report"]
    has_image = bool(report.image_path)
    if logger is not None:
        logger.log(state["run_id"], StageName.EXTRACT_INTENT, EventType.STAGE_STARTED, {"has_image": has_image})

    try:
        messages = build_stage1_messages(STAGE1_PROMPT, report)
        llm = model or get_model(StageName.EXTRACT_INTENT, has_image=has_image)
        intent = llm.with_structured_output(BugIntent).invoke(messages)
        if intent is None:
            raise RuntimeError("Stage 1 model returned no structured BugIntent.")
    except Exception as exc:
        state["status"] = RunStatus.FAILED
        if logger is not None:
            logger.log(
                state["run_id"],
                StageName.EXTRACT_INTENT,
                EventType.STAGE_FAILED,
                {"error_type": type(exc).__name__, "error": str(exc)},
            )
        raise

    status, proceed = _classify_stage1(intent)
    result = Stage1Result(status=status, proceed_to_stage2=proceed, intent=intent)
    state["intent"] = intent
    state["status"] = status

    if logger is not None:
        logger.log(state["run_id"], StageName.EXTRACT_INTENT, EventType.STAGE_COMPLETED, result.model_dump(mode="json"))
    return result
