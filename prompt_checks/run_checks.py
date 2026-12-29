"""CLI runner for deterministic contract & guardrail checks on versioned prompts.

Runs synthetic contract checks locally or logs them to LangSmith via its
`evaluate()` SDK API. Not a substitute for real-trace behavioral evals.
"""

from __future__ import annotations

import argparse
import json
import os
import time
from pathlib import Path
from typing import Any

from langsmith import tracing_context

from prompt_checks.checks import check_case, make_langsmith_checkers
from prompt_checks.datasets import (
    DATASETS_DIR,
    SUPPORTED_PROMPTS,
    CheckCase,
    load_dataset,
    sync_langsmith_dataset,
)
from prompt_checks.reporting import (
    CaseOutcome,
    CheckSummary,
    format_comparison_report,
    format_single_report,
    summarize_outcomes,
)
from prompt_checks.targets import run_check_target
from src.orchestrator.keys import load_keys
from src.orchestrator.models import get_model_by_spec, resolve_model_name
from src.orchestrator.prompt_registry import PROMPTS_DIR, PromptSpec, diff_prompts, load_prompt
from src.orchestrator.schemas import StageName
from src.orchestrator.tracing import create_tracing_client


def build_parser() -> argparse.ArgumentParser:
    """Create the argument parser for running deterministic prompt contract checks."""
    parser = argparse.ArgumentParser(
        description=(
            "Run deterministic contract & guardrail checks on versioned prompts "
            "(local or logged to LangSmith). Not a substitute for real-trace behavioral evals."
        )
    )
    parser.add_argument(
        "--prompt",
        required=True,
        choices=[*SUPPORTED_PROMPTS, "all"],
        help="Prompt ID to check, or 'all' for every supported prompt.",
    )
    parser.add_argument("--version", default=None, help="Prompt version (defaults to manifest active)")
    parser.add_argument(
        "--compare",
        nargs=2,
        metavar=("FROM_V", "TO_V"),
        default=None,
        help="Compare two immutable prompt versions side-by-side",
    )
    parser.add_argument(
        "--model",
        default=None,
        help="Optional provider:model override (e.g. openrouter:z-ai/glm-5.3:free, google_genai:gemini-2.5-pro)",
    )
    parser.add_argument(
        "--local",
        action="store_true",
        help="Run locally without syncing or uploading to LangSmith",
    )
    parser.add_argument("--limit", type=int, default=None, help="Optional cap on dataset cases per prompt")
    parser.add_argument(
        "--output",
        type=Path,
        default=None,
        help="Optional JSON file path to save structured CheckSummary results",
    )
    parser.add_argument("--datasets-dir", type=Path, default=DATASETS_DIR, help="Root directory for check datasets.")
    parser.add_argument("--prompts-dir", type=Path, default=PROMPTS_DIR, help="Root directory for prompt files.")
    return parser


def _field(obj: Any, name: str, default: Any = None) -> Any:
    if isinstance(obj, dict):
        return obj.get(name, default)
    return getattr(obj, name, default)


def run_local_checks(
    prompt_id: str,
    spec: PromptSpec,
    cases: list[CheckCase],
    model_obj: Any,
    model_label: str,
) -> CheckSummary:
    """Execute deterministic contract checks locally without syncing or uploading to LangSmith."""
    outcomes: list[CaseOutcome] = []
    with tracing_context(enabled=False, parent=False):
        for case in cases:
            started = time.perf_counter()
            try:
                output = run_check_target(
                    prompt_id,
                    case.inputs,
                    prompt_version=spec.version,
                    model=model_obj,
                )
                result = check_case(prompt_id, output, case.expected)
                latency_s = round(time.perf_counter() - started, 4)
                outcomes.append(
                    CaseOutcome(
                        case_id=case.id,
                        passed=result.passed,
                        scores=result.scores,
                        details=result.details,
                        latency_s=latency_s,
                    )
                )
            except Exception as exc:
                latency_s = round(time.perf_counter() - started, 4)
                outcomes.append(
                    CaseOutcome(
                        case_id=case.id,
                        passed=False,
                        error=f"{type(exc).__name__}: {exc}",
                        latency_s=latency_s,
                    )
                )
    return summarize_outcomes(
        prompt_spec=spec,
        model=model_label,
        mode="local",
        outcomes=outcomes,
    )


def _row_to_case_outcome(row: Any, index: int) -> CaseOutcome:
    example = _field(row, "example")
    run = _field(row, "run")
    metadata = _field(example, "metadata") or {}
    case_id = str(metadata.get("case_id") or f"case_{index}")

    run_error = _field(run, "error")
    latency_s = 0.0
    start_time = _field(run, "start_time")
    end_time = _field(run, "end_time")
    if start_time is not None and end_time is not None:
        latency_s = round((end_time - start_time).total_seconds(), 4)

    eval_container = _field(row, "evaluation_results") or {}
    eval_items = _field(eval_container, "results", []) or []
    scores: dict[str, float] = {}
    comments: list[str] = []
    for item in eval_items:
        key = _field(item, "key")
        score = _field(item, "score")
        comment = _field(item, "comment")
        if key is not None and score is not None:
            scores[str(key)] = float(score)
        if comment and str(comment) not in comments:
            comments.append(str(comment))

    if run_error:
        passed = False
    elif "pass" in scores:
        passed = scores["pass"] >= 1.0
    elif scores:
        passed = all(v >= 1.0 for v in scores.values())
    else:
        passed = False

    return CaseOutcome(
        case_id=case_id,
        passed=passed,
        scores=scores,
        details="; ".join(comments),
        latency_s=latency_s,
        error=str(run_error) if run_error else None,
    )


def run_langsmith_checks(
    prompt_id: str,
    spec: PromptSpec,
    cases: list[CheckCase],
    model_obj: Any,
    model_label: str,
) -> CheckSummary:
    """Sync synthetic check dataset and log deterministic contract checks via LangSmith."""
    api_key = os.getenv("LANGSMITH_API_KEY", "").strip()
    if not api_key or "replace" in api_key.lower() or api_key.lower() in {"your-key", "changeme"}:
        raise ValueError(
            "LANGSMITH_API_KEY must be set to a valid LangSmith API key (not a placeholder). "
            "Configure it in .env or pass --local to run without LangSmith."
        )

    from langsmith.evaluation import evaluate

    client = create_tracing_client()
    dataset_name = sync_langsmith_dataset(prompt_id, cases, client)

    def _target(inputs: dict[str, Any]) -> dict[str, Any]:
        return run_check_target(prompt_id, inputs, prompt_version=spec.version, model=model_obj)

    results = evaluate(
        _target,
        data=dataset_name,
        evaluators=make_langsmith_checkers(prompt_id),
        experiment_prefix=f"checks-{prompt_id}-{spec.version}-{spec.content_hash}",
        metadata={**spec.metadata, "prompt_ref": spec.ref, "model": model_label},
        client=client,
    )

    outcomes = [_row_to_case_outcome(row, idx) for idx, row in enumerate(results, start=1)]
    return summarize_outcomes(
        prompt_spec=spec,
        model=model_label,
        mode="langsmith",
        outcomes=outcomes,
        experiment_name=getattr(results, "experiment_name", None),
        experiment_url=getattr(results, "url", None),
    )


def _write_output(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2), encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    """Parse CLI arguments, run deterministic contract checks, and print/save reports."""
    args = build_parser().parse_args(argv)

    if args.compare is not None and args.version is not None:
        raise ValueError("--compare cannot be combined with --version.")
    if args.compare is not None and args.prompt == "all":
        raise ValueError("--compare cannot be combined with --prompt all.")
    if args.limit is not None and args.limit <= 0:
        raise ValueError("--limit must be a positive integer.")

    model_obj = get_model_by_spec(args.model) if args.model else None
    runner = run_local_checks if args.local else run_langsmith_checks

    if args.compare is not None:
        from_v, to_v = args.compare
        left_spec = load_prompt(args.prompt, version=from_v, prompts_dir=args.prompts_dir)
        right_spec = load_prompt(args.prompt, version=to_v, prompts_dir=args.prompts_dir)
        cases = load_dataset(args.prompt, datasets_dir=args.datasets_dir, limit=args.limit)

        left_label = args.model or resolve_model_name(StageName(left_spec.stage))
        right_label = args.model or resolve_model_name(StageName(right_spec.stage))
        left_summary = runner(args.prompt, left_spec, cases, model_obj, left_label)
        right_summary = runner(args.prompt, right_spec, cases, model_obj, right_label)
        prompt_diff = diff_prompts(args.prompt, from_v, to_v, prompts_dir=args.prompts_dir)

        print(format_comparison_report(left_summary, right_summary, prompt_diff))
        if args.output is not None:
            _write_output(
                args.output,
                {
                    "left": left_summary.model_dump(mode="json"),
                    "right": right_summary.model_dump(mode="json"),
                    "prompt_diff": prompt_diff,
                },
            )
        return 0

    prompt_ids = list(SUPPORTED_PROMPTS) if args.prompt == "all" else [args.prompt]
    summaries: list[CheckSummary] = []
    reports: list[str] = []
    for prompt_id in prompt_ids:
        spec = load_prompt(prompt_id, version=args.version, prompts_dir=args.prompts_dir)
        cases = load_dataset(prompt_id, datasets_dir=args.datasets_dir, limit=args.limit)
        model_label = args.model or resolve_model_name(StageName(spec.stage))
        summary = runner(prompt_id, spec, cases, model_obj, model_label)
        summaries.append(summary)
        reports.append(format_single_report(summary))

    print("\n\n".join(reports))
    if args.output is not None:
        payload: Any = (
            summaries[0].model_dump(mode="json")
            if len(summaries) == 1
            else [s.model_dump(mode="json") for s in summaries]
        )
        _write_output(args.output, payload)
    return 0


if __name__ == "__main__":
    # Only the real command loads keys. Importing or testing main() must never load real ones.
    load_keys()
    raise SystemExit(main())
