"""Stage 2 coordinator: try the page first, then read code only for the step that failed.

plan steps -> try every way in -> judge a failed step -> find its code
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Callable

from langsmith import traceable

from src.orchestrator.classify import run_classify
from src.orchestrator.event_logger import EventLogger
from src.orchestrator.gates import Stage2Result
from src.orchestrator.investigate import run_investigate
from src.orchestrator.models import ExternalCallError
from src.orchestrator.repo_agent import load_feature_map
from src.orchestrator.reproduce import run_reproduce
from src.orchestrator.schemas import EventType, StageName
from src.orchestrator.stage2_schemas import StageFailure
from src.orchestrator.state import SharedState
from src.sandbox.docker_runner import run_in_docker
from src.sandbox.results import ReproOutcome, ReproProof

NO_FEATURE_MAP = "This repository has no feature_map.md, so there is no list of what a user can do on the page."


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

    def _try_the_page(rejected: Stage2Result | None = None) -> Stage2Result:
        first_round = 1 if (rejected is not None and rejected.diagnosis is not None) else None
        try:
            ways = run_reproduce(
                state, feature_map, target_url, artifacts_dir,
                model=model, logger=logger, runner_fn=runner_fn,
                prompt_version=versions.get("plan_page_steps"), rejected=rejected,
            )
        except ExternalCallError as exc:
            if rejected is None:
                raise
            return Stage2Result(
                ways=rejected.ways,
                diagnosis=rejected.diagnosis,
                diagnosis_round=first_round,
                stage_error=StageFailure.from_exception(StageName.REPRODUCE, exc),
            )
        if isinstance(ways, str):
            if rejected is not None:
                return Stage2Result(ways=rejected.ways, diagnosis=rejected.diagnosis, not_tested_because=ways)
            return Stage2Result(not_tested_because=ways)
        if rejected is not None:
            second_shown = Stage2Result(ways=ways).shown
            if second_shown is not None and second_shown.proof.outcome == ReproOutcome.ENV_ERROR:
                err_msg = second_shown.proof.error or "Browser run failed with env_error."
                if logger is not None:
                    logger.log(
                        state["run_id"],
                        StageName.REPRODUCE,
                        EventType.STAGE_FAILED,
                        {"error_type": "EnvironmentError", "error": err_msg},
                    )
                return Stage2Result(
                    ways=rejected.ways,
                    diagnosis=rejected.diagnosis,
                    second_round_ways=ways,
                    diagnosis_round=first_round,
                    stage_error=StageFailure(
                        stage=StageName.REPRODUCE, error_type="EnvironmentError", error=err_msg
                    ),
                )
        try:
            return run_classify(
                state, ways, feature_map,
                model=model, logger=logger, prompt_version=versions.get("classify_bug_diagnosis"),
            )
        except ExternalCallError as exc:
            return Stage2Result(
                ways=rejected.ways if rejected is not None else ways,
                diagnosis=rejected.diagnosis if rejected is not None else None,
                second_round_ways=ways if rejected is not None else [],
                diagnosis_round=first_round,
                stage_error=StageFailure.from_exception(StageName.CLASSIFY, exc),
            )

    result = _try_the_page() if feature_map else Stage2Result(not_tested_because=NO_FEATURE_MAP)
    diagnosis_round = 1
    if result.wrong_steps_because is not None:
        # Only once. With more tries, the model could keep going until some step fails.
        result = _try_the_page(rejected=result)
        if result.stage_error is None:
            diagnosis_round = 2
    if result.bug_proven and result.shown and result.diagnosis and result.stage_error is None:
        try:
            cause = run_investigate(
                state, repo_root, result.shown, result.diagnosis, result.tried, feature_map,
                model=model, logger=logger, max_turns=max_search_turns,
                prompt_version=versions.get("investigate_codebase"),
            )
        except ExternalCallError as exc:
            result = Stage2Result(
                ways=result.ways,
                diagnosis=result.diagnosis,
                diagnosis_round=diagnosis_round,
                stage_error=StageFailure.from_exception(StageName.INVESTIGATE, exc),
            )
        else:
            result = Stage2Result(ways=result.ways, diagnosis=result.diagnosis, cause=cause)
    state["status"] = result.status
    return result
