"""Command-line entrypoint for running Stage 1 and optional Stage 2."""

import argparse
import json
from pathlib import Path

from dotenv import load_dotenv

from src.orchestrator.event_logger import EventLogger
from src.orchestrator.schemas import BugReportInput
from src.orchestrator.stage1_intent import run_stage1
from src.orchestrator.stage2_repro import run_stage2
from src.orchestrator.state import create_initial_state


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
    parser.add_argument("--artifacts-dir", default=".artifacts", help="Directory for Playwright artifacts.")
    return parser


def main(argv: list[str] | None = None) -> int:
    """Parse CLI arguments, execute Stage 1 (and Stage 2 when configured), and print JSON."""
    load_dotenv()
    args = build_parser().parse_args(argv)
    if bool(args.repo_path) != bool(args.target_url):
        raise ValueError("Pass both --repo-path and --target-url together to run Stage 2.")

    report = BugReportInput(text=args.text, image_path=args.image)
    state = create_initial_state(report)
    logger = EventLogger(args.log_file) if args.log_file else None
    stage1_result = run_stage1(state, logger=logger)

    if not args.repo_path or not stage1_result.proceed_to_stage2:
        print(stage1_result.model_dump_json(indent=2))
        return 0

    artifacts_dir = Path(args.artifacts_dir) / state["run_id"]
    stage2_result = run_stage2(
        state,
        repo_root=args.repo_path,
        target_url=args.target_url,
        artifacts_dir=artifacts_dir,
        logger=logger,
    )
    print(json.dumps({
        "run_id": state["run_id"],
        "stage1": stage1_result.model_dump(mode="json"),
        "stage2": stage2_result.model_dump(mode="json"),
    }, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
