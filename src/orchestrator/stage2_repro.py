"""Stage 2 coordinator: try the page first, then read code only for the step that failed.

plan steps -> try every way in -> judge a failed step -> find its code
"""

from __future__ import annotations

from pathlib import Path
import traceback

from langchain_core.language_models import BaseChatModel

from src.orchestrator.classify import run_classify
from src.orchestrator.event_logger import EventLogger, safe_error_text, write_stderr
from src.orchestrator.gates import RunResult
from src.orchestrator.investigate import run_investigate
from src.orchestrator.redaction import hide_secrets_in_text
from src.orchestrator.repo_agent import load_feature_map
from src.orchestrator.reproduce import RunnerFn, run_reproduce
from src.orchestrator.schemas import EventType, RunStatus, StageName
from src.orchestrator.stage2_schemas import Attempt, StageFailure
from src.orchestrator.state import SharedState
from src.orchestrator.tracing import traced
from src.sandbox.docker_runner import run_in_docker
from src.sandbox.results import AttemptOutcome

NO_FEATURE_MAP = "This repository has no feature_map.md, so there is no list of what a user can do on the page."


def _record_failure(
    state: SharedState, logger: EventLogger | None, stage: StageName, exc: Exception
) -> StageFailure:
    """Emit the redacted full traceback to stderr and ensure the event log records it."""
    tb_text = hide_secrets_in_text("".join(traceback.format_exception(exc)))
    write_stderr(tb_text)
    if logger is not None and state["status"] != RunStatus.FAILED:
        logger.log(
            state["run_id"],
            stage,
            EventType.STAGE_FAILED,
            {"error_type": type(exc).__name__, "error": safe_error_text(exc), "traceback": tb_text},
        )
    return StageFailure.from_exception(stage, exc)


@traced("stage2_repro_classify", "chain")
def run_stage2(
    state: SharedState,
    repo_root: str | Path,
    target_url: str,
    artifacts_dir: str | Path,
    model: BaseChatModel | None = None,
    logger: EventLogger | None = None,
    runner_fn: RunnerFn = run_in_docker,
) -> RunResult:
    """Find the first step that fails for a user, and the code behind it."""
    if state.get("summary") is None:
        raise ValueError("Stage 2 requires state['summary'] from Stage 1.")
    feature_map = load_feature_map(Path(repo_root))

    stage = StageName.REPRODUCE
    round2_ways: list[Attempt] = []

    def _try_the_page(round_num: int, rejected: RunResult | None = None) -> RunResult:
        nonlocal stage, round2_ways
        stage = StageName.REPRODUCE
        ways = run_reproduce(
            state, feature_map=feature_map, target_url=target_url, artifacts_dir=artifacts_dir,
            model=model, logger=logger, runner_fn=runner_fn, rejected=rejected,
        )
        if isinstance(ways, str):
            return RunResult(not_tested_because=ways)
        if rejected is not None:
            round2_ways = ways
            shown = RunResult(ways=ways).shown
            if rejected.opinion is not None and shown is not None and shown.record.outcome == AttemptOutcome.ENV_ERROR:
                err_msg = shown.record.error or "Browser run failed with env_error."
                write_stderr(f"Stage reproduce failed: {hide_secrets_in_text(err_msg)}\n")
                return RunResult(
                    ways=rejected.ways, other_round_ways=ways,
                    opinion=rejected.opinion, opinion_round=rejected.opinion_round,
                    stage_error=StageFailure(stage=StageName.REPRODUCE, error_type="EnvironmentError", error=err_msg),
                )
        stage = StageName.CLASSIFY
        classified = run_classify(state, ways, feature_map, model=model, logger=logger)
        return classified.judged_in_round(round_num) if classified.opinion else classified

    result = _try_the_page(1) if feature_map else RunResult(not_tested_because=NO_FEATURE_MAP)
    tried_second = False
    if result.wrong_steps_because is not None and result.opinion is None:
        # No opinion exists yet (e.g. SCRIPT_ERROR in round 1): failures behave as at base.
        tried_second = True
        second = _try_the_page(2, rejected=result)
        result = (
            second.with_other_round(result.ways)
            if second.ways
            else RunResult(ways=result.ways, not_tested_because=second.not_tested_because)
        )
        round2_ways = []

    if result.opinion is not None:
        fallback = result
        try:
            if result.wrong_steps_because is not None and not tried_second:
                # Only once. With more tries, the model could keep going until some step fails.
                second = _try_the_page(2, rejected=result)
                if second.stage_error is not None:
                    result = second
                elif second.ways:
                    result = second.with_other_round(result.ways)
                    fallback, round2_ways = result, []
                else:
                    result = result.not_tested(second.not_tested_because)
            if result.problem_seen and result.shown and result.opinion and result.stage_error is None:
                stage = StageName.INVESTIGATE
                code = run_investigate(
                    state, repo_root, result.shown, result.opinion, result.tried, feature_map,
                    model=model, logger=logger,
                )
                result = result.with_suspected_code(code)
        except Exception as exc:
            result = fallback.stopped_by(
                other_round_ways=round2_ways or fallback.other_round_ways,
                failure=_record_failure(state, logger, stage, exc),
            )
    state["status"] = result.status
    return result
