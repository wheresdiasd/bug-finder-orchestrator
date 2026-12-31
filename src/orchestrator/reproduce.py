"""Reproduce stage: the model plans the page steps, and our own code does them in the sandbox."""

from __future__ import annotations

from pathlib import Path
from typing import Callable

from langchain_core.language_models import BaseChatModel
from pydantic import JsonValue
from langsmith.utils import ContextThreadPoolExecutor

from src.orchestrator.event_logger import EventLogger, failure_logged, log_stage
from src.orchestrator.failure_sorting import mark_setup_block
from src.orchestrator.gates import RunResult
from src.orchestrator.models import ask, get_model, resolve_model_name
from src.orchestrator.page_steps import plan_problem, write_script
from src.orchestrator.prompt_registry import load_prompt, stamp_prompt_metadata
from src.orchestrator.schemas import EventType, RunStatus, StageName
from src.orchestrator.stage2_prompts import build_check_plan_messages
from src.orchestrator.stage2_schemas import Attempt, CheckPlan, WayIn
from src.orchestrator.state import SharedState, start_step, track_stage
from src.orchestrator.tracing import traced
from src.sandbox.docker_runner import run_in_docker
from src.sandbox.results import AttemptOutcome, BrowserRecord
from src.sandbox.runner_client import runner_socket
from src.sandbox.script_validator import ValidatedScript

PROMPT_ID = "plan_page_steps"
# What a browser runner is: the website address, the attempt folder and a checked script go in, a browser record comes out.
RunnerFn = Callable[[str, Path, ValidatedScript], BrowserRecord]


def make_plan(
    state: SharedState, feature_map: str, llm: BaseChatModel, system_prompt: str, rejected: RunResult | None = None
) -> CheckPlan:
    """Ask the model for page steps. A plan that can't run is sent back once with the reason."""
    summary = state.get("summary")
    if summary is None:
        raise ValueError("Reproduce stage requires state['summary'] from Stage 1.")
    problem: str | None = None
    for _ in range(2):
        plan = ask(
            llm,
            CheckPlan,
            build_check_plan_messages(
                system_prompt, state["report"].text, summary, feature_map, rejected=rejected, problem=problem
            ),
            who="Reproduce stage",
        )
        if plan.cannot_test.strip() and not plan.ways_in:
            return plan
        problem = plan_problem(plan, feature_map)
        if problem is None:
            return plan
    return CheckPlan(cannot_test=f"The model gave two plans that can't run. The last problem: {problem}")


def _sort_result(record: BrowserRecord, first_line: int, step_count: int, target_url: str) -> tuple[BrowserRecord, int | None]:
    """Return the record and the number of the step that failed, if one did."""
    if record.outcome == AttemptOutcome.PASSED:
        return record, None
    index = (record.failing_line or 0) - first_line
    if not 0 <= index < step_count:
        # The page never got to a step, so this is not a bug and not a mistake in the plan.
        return mark_setup_block(record.with_outcome(AttemptOutcome.ENV_ERROR), target_url), None
    # A click that can't happen is a failed step too. Two elements with one name is a mistake in the plan.
    if record.outcome == AttemptOutcome.SCRIPT_ERROR and "strict mode violation" not in (record.error or ""):
        record = record.with_outcome(AttemptOutcome.ASSERTION_FAILED)
    return mark_setup_block(record, target_url), index


@traced("docker_playwright_sandbox", "tool")
def _run_sandbox(
    target_url: str,
    attempt_dir: Path,
    repro_code: ValidatedScript,
    runner_fn: RunnerFn,
) -> BrowserRecord:
    return runner_fn(target_url, attempt_dir, repro_code)


def try_way(
    plan: CheckPlan, way: WayIn, attempt: int, target_url: str, artifacts_dir: Path, runner_fn: RunnerFn
) -> Attempt:
    """Do the steps of one way in, on a fresh page."""
    script, first_line = write_script(plan, way)
    steps = way.steps + plan.then
    record = _run_sandbox(target_url, artifacts_dir / f"attempt_{attempt}", script, runner_fn).numbered(attempt)
    record, failed = _sort_result(record, first_line, len(steps), target_url)
    return Attempt(
        label=way.label, steps=[step.describe() for step in steps], failed_step=failed, script=script, record=record
    )


def _try_all(
    plan: CheckPlan, first_attempt: int, target_url: str, artifacts_dir: Path, runner_fn: RunnerFn
) -> list[Attempt]:
    """Try every way in, and return the results in the order of the plan."""

    def _try(numbered: tuple[int, WayIn]) -> Attempt:
        return try_way(plan, numbered[1], numbered[0], target_url, artifacts_dir, runner_fn)

    # The runner gives each test its own website copy. Without the runner there is only one website.
    at_once = max(1, len(plan.ways_in)) if runner_socket() else 1
    # Threads fit because they only wait for a browser. This pool also keeps LangSmith's link to the run.
    with ContextThreadPoolExecutor(max_workers=at_once) as pool:
        return list(pool.map(_try, list(enumerate(plan.ways_in, first_attempt))))


@traced("stage2_reproduce", "chain")
def run_reproduce(
    state: SharedState,
    *,
    feature_map: str,
    target_url: str,
    artifacts_dir: str | Path,
    model: BaseChatModel | None = None,
    logger: EventLogger | None = None,
    runner_fn: RunnerFn = run_in_docker,
    prompt_version: str | None = None,
    rejected: RunResult | None = None,
) -> list[Attempt] | str:
    """Try every way in and return the results, or the reason why the page can't be tested.

    `rejected` is the last result, when its steps did not show the reported bug.
    """
    # Set before the prompt loads, so a crash anywhere in this stage names it.
    with track_stage(state, StageName.REPRODUCE):
        run_id = state["run_id"]
        prompt = load_prompt(PROMPT_ID, version=prompt_version)
        stage = StageName.REPRODUCE
        start_step(state, stage, prompt, resolve_model_name(stage))
        started: dict[str, JsonValue] = {"target_url": target_url, **stamp_prompt_metadata(prompt)}
        if rejected is not None:
            started["rejected_because"] = rejected.wrong_steps_because
        log_stage(logger, run_id, stage, EventType.STAGE_STARTED, started)

        with failure_logged(state, logger, stage):
            plan = make_plan(state, feature_map, model or get_model(StageName.REPRODUCE), prompt.body, rejected)
            ways = _try_all(plan, len(state["attempts"]) + 1, target_url, Path(artifacts_dir), runner_fn)
            state["attempts"].extend(ways)

        logged_ways: list[JsonValue] = [{"result": way.describe(), "outcome": way.record.outcome.value, "attempt": way.record.attempt} for way in ways]
        shown = RunResult(ways=ways).shown
        if rejected is not None and rejected.opinion is not None and shown is not None and shown.record.outcome == AttemptOutcome.ENV_ERROR:
            state["status"] = RunStatus.FAILED
            log_stage(logger, run_id, stage, EventType.STAGE_FAILED, {
                "error_type": "EnvironmentError",
                "error": shown.record.error or "Browser run failed with env_error.",
                "plan": plan.model_dump(mode="json"),
                "ways": logged_ways,
            })
        else:
            log_stage(logger, run_id, stage, EventType.STAGE_COMPLETED, {
                "plan": plan.model_dump(mode="json"),
                "ways": logged_ways,
            })
        return ways or plan.cannot_test
