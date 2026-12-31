"""Command-line entrypoint for running Stage 1 and optional Stage 2."""

import argparse
import json
import os
from pathlib import Path

from langchain_core.callbacks import get_usage_metadata_callback
from pydantic import JsonValue

from src.orchestrator.event_logger import EventLogger
from src.orchestrator.keys import load_keys
from src.orchestrator.schemas import BugReportInput, RunStatus
from src.orchestrator.stage1_intent import run_stage1
from src.orchestrator.stage2_repro import run_stage2
from src.orchestrator.state import SharedState, create_initial_state
from src.orchestrator.tracing import traced


def build_parser() -> argparse.ArgumentParser:
    """Create the argument parser for the orchestrator CLI."""
    parser = argparse.ArgumentParser(
        description="Run Stage 1 bug intent extraction and optional Stage 2 repro & classification."
    )
    parser.add_argument("--text", required=True, help="Bug report description text.")
    parser.add_argument("--image", default=None, help="Optional screenshot file path.")
    parser.add_argument("--log-file", default=None, help="Optional JSONL event log path.")
    parser.add_argument("--repo-path", default=None, help="Target repo root to enable Stage 2.")
    parser.add_argument("--target-url", default=None, help="Running target URL to enable Stage 2.")
    parser.add_argument("--artifacts-dir", default=os.getenv("BF_RUNS_DIR", ".artifacts"), help="Directory for Playwright artifacts.")
    return parser


@traced("bug_finder_run", "chain")
def _run_pipeline(
    state: SharedState,
    *,
    repo_path: str | None,
    target_url: str | None,
    artifacts_dir: str,
    logger: EventLogger | None,
) -> dict[str, JsonValue] | str:
    stage1_result = run_stage1(state, logger=logger)
    if not repo_path or not stage1_result.proceed_to_stage2:
        return json.dumps(stage1_result.model_dump(mode="json"), indent=2, ensure_ascii=False)

    run_artifacts = Path(artifacts_dir) / state["run_id"]
    stage2_result = run_stage2(
        state,
        repo_root=repo_path,
        target_url=target_url or "",
        artifacts_dir=run_artifacts,
        logger=logger,
    )
    return {
        "run_id": state["run_id"],
        "stage1": stage1_result.model_dump(mode="json"),
        "stage2": stage2_result.model_dump(mode="json"),
    }


def main(argv: list[str] | None = None) -> int:
    """Parse CLI arguments, execute Stage 1 (and Stage 2 when configured), and print JSON."""
    args = build_parser().parse_args(argv)
    if bool(args.repo_path) != bool(args.target_url):
        raise ValueError("Pass both --repo-path and --target-url together to run Stage 2.")

    report = BugReportInput(text=args.text, image_path=args.image)
    state = create_initial_state(report)
    logger = EventLogger(args.log_file) if args.log_file else None
    with get_usage_metadata_callback() as usage:
        try:
            output = _run_pipeline(
                state,
                repo_path=args.repo_path,
                target_url=args.target_url,
                artifacts_dir=args.artifacts_dir,
                logger=logger,
            )
            text = output if isinstance(output, str) else json.dumps(output, indent=2)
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
