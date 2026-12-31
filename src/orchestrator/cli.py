"""Command-line entrypoint for running Stage 1 and optional Stage 2."""

import argparse
from collections.abc import Callable
from datetime import datetime, timezone
import json
import os
from pathlib import Path

from langchain_core.callbacks import get_usage_metadata_callback
from pydantic import BaseModel, ConfigDict

from src.orchestrator.event_logger import EventLogger, safe_error_text, stdout_for_one_answer, traceback_text, write_stderr
from src.orchestrator.finished_run import (
    Crashed, Ending, FinishedRun, StoppedAfterReading, Tested, extract_tokens, finished_run_line,
)
from src.orchestrator.gates import ReadingResult, RunResult
from src.orchestrator.keys import load_keys
from src.orchestrator.redaction import hide_secrets_in_text
from src.orchestrator.schemas import BugReportInput, RunStatus
from src.orchestrator.stage1_intent import run_stage1
from src.orchestrator.stage2_repro import run_stage2
from src.orchestrator.state import SharedState, create_initial_state
from src.orchestrator.tracing import traced
from src.sandbox.runner_service import RUN_ID_RE

# A crash's error is kept short in the record, as a stage failure's is.
MAX_CRASH_ERROR_CHARS = 1000


class Stage1Output(BaseModel):
    """CLI pipeline result when execution stops after Stage 1."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    stage1: ReadingResult


class Stage2Output(BaseModel):
    """CLI pipeline result when both Stage 1 and Stage 2 run."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    run_id: str
    stage1: ReadingResult
    stage2: RunResult


PipelineOutput = Stage1Output | Stage2Output


def format_cli_output(output: PipelineOutput) -> str:
    """Format a typed pipeline result as the exact JSON printed on stdout."""
    match output:
        case Stage1Output(stage1=stage1):
            return json.dumps(stage1.model_dump(mode="json"), indent=2, ensure_ascii=False)
        case Stage2Output(run_id=run_id, stage1=stage1, stage2=stage2):
            return json.dumps(
                {
                    "run_id": run_id,
                    "stage1": stage1.model_dump(mode="json"),
                    "stage2": stage2.model_dump(mode="json"),
                },
                indent=2,
            )


def _run_id(text: str) -> str:
    if not RUN_ID_RE.fullmatch(text):
        raise argparse.ArgumentTypeError("a run ID is 12 lowercase hex characters")
    return text


def build_parser() -> argparse.ArgumentParser:
    """Create the argument parser for the orchestrator CLI."""
    parser = argparse.ArgumentParser(
        description="Run Stage 1 bug report summary and optional Stage 2 repro & classification."
    )
    parser.add_argument("--text", required=True, help="Bug report description text.")
    parser.add_argument("--image", default=None, help="Optional screenshot file path.")
    parser.add_argument("--log-file", default=None, help="Optional JSONL event log path.")
    parser.add_argument("--repo-path", default=None, help="Target repo root to enable Stage 2.")
    parser.add_argument("--target-url", default=None, help="Running target URL to enable Stage 2.")
    parser.add_argument("--artifacts-dir", default=os.getenv("BF_RUNS_DIR", ".artifacts"), help="Directory for Playwright artifacts.")
    parser.add_argument("--run-id", type=_run_id, default=None, help="Run ID chosen by ./bf: 12 lowercase hex characters.")
    parser.add_argument(
        "--emit-finished-run",
        action="store_true",
        help="Print one FinishedRun JSON line instead of the answer, for ./bf to save. Needs --run-id.",
    )
    return parser


@traced("bug_finder_run", "chain")
def _run_pipeline(
    state: SharedState,
    *,
    repo_path: str | None,
    target_url: str | None,
    artifacts_dir: str,
    logger: EventLogger | None,
) -> PipelineOutput:
    stage1_result = run_stage1(state, logger=logger)
    if not repo_path or not stage1_result.proceed_to_stage2:
        return Stage1Output(stage1=stage1_result)

    run_artifacts = Path(artifacts_dir) / state["run_id"]
    stage2_result = run_stage2(
        state,
        repo_root=repo_path,
        target_url=target_url or "",
        artifacts_dir=run_artifacts,
        logger=logger,
    )
    return Stage2Output(
        run_id=state["run_id"],
        stage1=stage1_result,
        stage2=stage2_result,
    )


def _ending(output: PipelineOutput) -> Ending:
    match output:
        case Stage1Output(stage1=reading):
            return StoppedAfterReading(reading=reading)
        case Stage2Output(stage1=reading, stage2=result):
            return Tested(reading=reading, result=result)


def _crashed(state: SharedState, exc: Exception) -> Crashed:
    error = hide_secrets_in_text(safe_error_text(exc))
    if len(error) > MAX_CRASH_ERROR_CHARS:
        error = f"{error[:MAX_CRASH_ERROR_CHARS]}...[truncated]"
    summary = state["summary"]
    return Crashed(
        stage=state["current_stage"],
        error_type=type(exc).__name__,
        error=error,
        reading=None if summary is None else ReadingResult(summary=summary),
    )


def _emit_finished_run(state: SharedState, run: Callable[[], PipelineOutput], logger: EventLogger | None) -> int:
    """Run the pipeline and write one FinishedRun line to stdout. Anything else written to stdout goes to stderr."""
    with stdout_for_one_answer() as write_answer:
        with get_usage_metadata_callback() as usage:
            try:
                ending = _ending(run())
            except Exception as exc:
                write_stderr(traceback_text(exc))
                ending = _crashed(state, exc)
            finally:
                if logger is not None:
                    logger.log_usage(state["run_id"], usage.usage_metadata)
        finished = FinishedRun(
            run_id=state["run_id"],
            ended_at=datetime.now(timezone.utc).isoformat(),
            ending=ending,
            attempts=state["attempts"],
            steps=state["steps"],
            tokens=extract_tokens(usage.usage_metadata, state["steps"]),
            feature_map=state["feature_map"],
            bug_finder_commit=os.getenv("BF_COMMIT", "unknown"),
        )
        write_answer(finished_run_line(finished))
    return 1 if isinstance(ending, Crashed) or state["status"] == RunStatus.FAILED else 0


def main(argv: list[str] | None = None) -> int:
    """Parse CLI arguments, execute Stage 1 (and Stage 2 when configured), and print JSON."""
    args = build_parser().parse_args(argv)
    if bool(args.repo_path) != bool(args.target_url):
        raise ValueError("Pass both --repo-path and --target-url together to run Stage 2.")
    if args.emit_finished_run and args.run_id is None:
        raise ValueError("Pass --run-id with --emit-finished-run, so the saved record names its run.")

    report = BugReportInput(text=args.text, image_path=args.image)
    state = create_initial_state(report, run_id=args.run_id)
    logger = EventLogger(args.log_file) if args.log_file else None

    def run() -> PipelineOutput:
        return _run_pipeline(
            state,
            repo_path=args.repo_path,
            target_url=args.target_url,
            artifacts_dir=args.artifacts_dir,
            logger=logger,
        )

    if args.emit_finished_run:
        return _emit_finished_run(state, run, logger)
    with get_usage_metadata_callback() as usage:
        try:
            output = run()
            text = format_cli_output(output)
            print(text.encode("utf-8", errors="replace").decode("utf-8"), flush=True)
        finally:
            # Also logged when the run fails, because those calls are charged too.
            if logger is not None:
                logger.log_usage(state["run_id"], usage.usage_metadata)
    return 1 if state["status"] == RunStatus.FAILED else 0


if __name__ == "__main__":
    # Only the real command loads keys. Importing or testing main() must never load real ones.
    load_keys()
    raise SystemExit(main())
