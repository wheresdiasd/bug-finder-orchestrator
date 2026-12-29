"""Stage 2 coordinator: try the page first, then read code only for the step that failed.

plan steps -> try every way in -> judge a failed step -> find its code
"""

from __future__ import annotations

from pathlib import Path
import traceback
from typing import Any, Callable

from langsmith import traceable

from src.orchestrator.classify import run_classify
from src.orchestrator.event_logger import EventLogger, safe_error_text, write_stderr
from src.orchestrator.gates import Stage2Result
from src.orchestrator.investigate import run_investigate
from src.orchestrator.redaction import hide_secrets
from src.orchestrator.repo_agent import load_feature_map
from src.orchestrator.reproduce import run_reproduce
from src.orchestrator.schemas import EventType, RunStatus, StageName
from src.orchestrator.stage2_schemas import StageFailure, WayResult
from src.orchestrator.state import SharedState
from src.sandbox.docker_runner import run_in_docker
from src.sandbox.results import ReproOutcome, ReproProof

NO_FEATURE_MAP = "This repository has no feature_map.md, so there is no list of what a user can do on the page."


def _record_failure(
    state: SharedState, logger: EventLogger | None, stage: StageName, exc: Exception
) -> StageFailure:
    """Emit the redacted full traceback to stderr and ensure the event log records it."""
    tb_text = str(hide_secrets("".join(traceback.format_exception(exc))))
    write_stderr(tb_text)
    if logger is not None and state["status"] != RunStatus.FAILED:
        logger.log(
            state["run_id"],
            stage,
            EventType.STAGE_FAILED,
            {"error_type": type(exc).__name__, "error": safe_error_text(exc), "traceback": tb_text},
        )
    return StageFailure.from_exception(stage, exc)


@traceable(name="stage2_repro_classify", run_type="chain")
def run_stage2(
    state: SharedState,
    repo_root: str | Path,
    target_url: str,
    artifacts_dir: str | Path,
    model: Any = None,
    logger: EventLogger | None = None,
    max_search_turns: int = 8,
    runner_fn: Callable[..., ReproProof] = run_in_docker,
    prompt_versions: dict[str, str] | None = None,
) -> Stage2Result:
    """Find the first step that fails for a user, and the code behind it."""
    if state.get("intent") is None:
        raise ValueError("Stage 2 requires state['intent'] from Stage 1.")
    versions = prompt_versions or {}
    feature_map = load_feature_map(Path(repo_root))

    stage = StageName.REPRODUCE
    round2_ways: list[WayResult] = []

    def _try_the_page(round_num: int, rejected: Stage2Result | None = None) -> Stage2Result:
        nonlocal stage, round2_ways
        stage = StageName.REPRODUCE
        ways = run_reproduce(
            state, feature_map, target_url, artifacts_dir,
            model=model, logger=logger, runner_fn=runner_fn,
            prompt_version=versions.get("plan_page_steps"), rejected=rejected,
        )
        if isinstance(ways, str):
            return Stage2Result(not_tested_because=ways)
        if rejected is not None:
            round2_ways = ways
            shown = Stage2Result(ways=ways).shown
            if rejected.diagnosis is not None and shown is not None and shown.proof.outcome == ReproOutcome.ENV_ERROR:
                err_msg = shown.proof.error or "Browser run failed with env_error."
                write_stderr(f"Stage reproduce failed: {hide_secrets(err_msg)}\n")
                return Stage2Result(
                    ways=rejected.ways, other_round_ways=ways,
                    diagnosis=rejected.diagnosis, diagnosis_round=rejected.diagnosis_round,
                    stage_error=StageFailure(stage=StageName.REPRODUCE, error_type="EnvironmentError", error=err_msg),
                )
        stage = StageName.CLASSIFY
        classified = run_classify(
            state, ways, feature_map,
            model=model, logger=logger, prompt_version=versions.get("classify_bug_diagnosis"),
        )
        return classified.model_copy(update={"diagnosis_round": round_num}) if classified.diagnosis else classified

    result = _try_the_page(1) if feature_map else Stage2Result(not_tested_because=NO_FEATURE_MAP)
    tried_second = False
    if result.wrong_steps_because is not None and result.diagnosis is None:
        # No diagnosis exists yet (e.g. SCRIPT_ERROR in round 1): failures behave as at base.
        tried_second = True
        second = _try_the_page(2, rejected=result)
        result = (
            second.model_copy(update={"other_round_ways": result.ways})
            if second.ways
            else Stage2Result(ways=result.ways, not_tested_because=second.not_tested_because)
        )
        round2_ways = []

    if result.diagnosis is not None:
        fallback = result
        try:
            if result.wrong_steps_because is not None and not tried_second:
                # Only once. With more tries, the model could keep going until some step fails.
                second = _try_the_page(2, rejected=result)
                if second.stage_error is not None:
                    result = second
                elif second.ways:
                    result = second.model_copy(update={"other_round_ways": result.ways})
                    fallback, round2_ways = result, []
                else:
                    result = result.model_copy(update={"not_tested_because": second.not_tested_because})
            if result.bug_proven and result.shown and result.diagnosis and result.stage_error is None:
                stage = StageName.INVESTIGATE
                cause = run_investigate(
                    state, repo_root, result.shown, result.diagnosis, result.tried, feature_map,
                    model=model, logger=logger, max_turns=max_search_turns,
                    prompt_version=versions.get("investigate_codebase"),
                )
                result = result.model_copy(update={"cause": cause})
        except Exception as exc:
            result = fallback.model_copy(
                update={
                    "other_round_ways": round2_ways or fallback.other_round_ways,
                    "stage_error": _record_failure(state, logger, stage, exc),
                }
            )
    state["status"] = result.status
    return result
