"""Stage 2 coordinator: try the page first, then read code only for the step that failed.

plan steps -> try every way in -> judge a failed step -> find its code
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Callable

from src.orchestrator.classify import run_classify
from src.orchestrator.event_logger import EventLogger
from src.orchestrator.gates import Stage2Result
from src.orchestrator.investigate import run_investigate
from src.orchestrator.repo_agent import load_feature_map
from src.orchestrator.reproduce import run_reproduce
from src.orchestrator.state import SharedState
from src.orchestrator.tracing import traced
from src.sandbox.docker_runner import run_in_docker
from src.sandbox.results import ReproProof

NO_FEATURE_MAP = "This repository has no feature_map.md, so there is no list of what a user can do on the page."


@traced(name="stage2_repro_classify", run_type="chain")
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
        ways = run_reproduce(
            state, feature_map, target_url, artifacts_dir,
            model=model, logger=logger, runner_fn=runner_fn,
            prompt_version=versions.get("plan_page_steps"), rejected=rejected,
        )
        if isinstance(ways, str):
            return Stage2Result(not_tested_because=ways)
        return run_classify(
            state, ways, feature_map,
            model=model, logger=logger, prompt_version=versions.get("classify_bug_diagnosis"),
        )

    result = _try_the_page() if feature_map else Stage2Result(not_tested_because=NO_FEATURE_MAP)
    if result.wrong_steps_because is not None:
        # Only once. With more tries, the model could keep going until some step fails.
        second = _try_the_page(rejected=result)
        # Without a second plan, the first result is still the best evidence.
        result = second if second.ways else Stage2Result(
            ways=result.ways, diagnosis=result.diagnosis, not_tested_because=second.not_tested_because
        )
    if result.bug_proven and result.shown and result.diagnosis:
        cause = run_investigate(
            state, repo_root, result.shown, result.diagnosis, result.tried, feature_map,
            model=model, logger=logger, max_turns=max_search_turns,
            prompt_version=versions.get("investigate_codebase"),
        )
        result = Stage2Result(ways=result.ways, diagnosis=result.diagnosis, cause=cause)
    state["status"] = result.status
    return result
