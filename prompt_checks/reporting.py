"""Structured outcome summaries and terminal report formatters for deterministic contract & guardrail checks."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

from src.orchestrator.prompt_registry import PromptSpec


class CaseOutcome(BaseModel):
    """Execution and deterministic check result for a single contract-check case."""

    case_id: str
    passed: bool
    scores: dict[str, float] = Field(default_factory=dict)
    details: str = ""
    latency_s: float = 0.0
    error: str | None = None


class CheckSummary(BaseModel):
    """Aggregated deterministic contract & guardrail check summary for a prompt version and model."""

    prompt_id: str
    prompt_version: str
    prompt_hash: str
    prompt_ref: str
    model: str
    mode: Literal["local", "langsmith"]
    pass_rate: float
    metric_averages: dict[str, float]
    cases: list[CaseOutcome]
    experiment_name: str | None = None
    experiment_url: str | None = None


def summarize_outcomes(
    *,
    prompt_spec: PromptSpec,
    model: str,
    mode: Literal["local", "langsmith"],
    outcomes: list[CaseOutcome],
    experiment_name: str | None = None,
    experiment_url: str | None = None,
) -> CheckSummary:
    """Aggregate case-level outcomes into pass rate and rounded metric averages."""
    pass_rate = sum(1 for c in outcomes if c.passed) / len(outcomes) if outcomes else 0.0

    metric_buckets: dict[str, list[float]] = {}
    for outcome in outcomes:
        for key, value in outcome.scores.items():
            metric_buckets.setdefault(key, []).append(float(value))

    metric_averages = {
        key: round(sum(values) / len(values), 4)
        for key, values in metric_buckets.items()
    }

    return CheckSummary(
        prompt_id=prompt_spec.id,
        prompt_version=prompt_spec.version,
        prompt_hash=prompt_spec.content_hash,
        prompt_ref=prompt_spec.ref,
        model=model,
        mode=mode,
        pass_rate=pass_rate,
        metric_averages=metric_averages,
        cases=outcomes,
        experiment_name=experiment_name,
        experiment_url=experiment_url,
    )


def format_single_report(summary: CheckSummary) -> str:
    """Format a single deterministic contract & guardrail check summary as a readable terminal report."""
    passed_count = sum(1 for c in summary.cases if c.passed)
    lines = [
        f"=== Prompt Contract Check Report: {summary.prompt_ref} ===",
        f"Model:      {summary.model}",
        f"Mode:       {summary.mode}",
    ]
    if summary.experiment_name:
        lines.append(f"Experiment: {summary.experiment_name}")
    if summary.experiment_url:
        lines.append(f"URL:        {summary.experiment_url}")
    lines.append(f"Pass Rate:  {summary.pass_rate:.1%} ({passed_count}/{len(summary.cases)})")

    if summary.metric_averages:
        lines.append("Metrics:")
        for key, value in summary.metric_averages.items():
            lines.append(f"  - {key}: {value:.4f}")

    failed = [c for c in summary.cases if not c.passed]
    if failed:
        lines.append(f"Failed Cases ({len(failed)}):")
        for case in failed:
            reason = case.error or case.details or "failed without details"
            lines.append(f"  - {case.case_id}: {reason}")
    else:
        lines.append("Failed Cases: none")

    return "\n".join(lines)


def _format_metric_table(left: CheckSummary, right: CheckSummary) -> list[str]:
    metric_keys = list(dict.fromkeys([*left.metric_averages.keys(), *right.metric_averages.keys()]))
    rows: list[tuple[str, str, str, str]] = [
        (
            "pass_rate",
            f"{left.pass_rate:.4f}",
            f"{right.pass_rate:.4f}",
            f"{right.pass_rate - left.pass_rate:+.4f}",
        )
    ]
    for key in metric_keys:
        l_val = left.metric_averages.get(key)
        r_val = right.metric_averages.get(key)
        l_str = f"{l_val:.4f}" if l_val is not None else "-"
        r_str = f"{r_val:.4f}" if r_val is not None else "-"
        delta_str = f"{r_val - l_val:+.4f}" if (l_val is not None and r_val is not None) else "-"
        rows.append((key, l_str, r_str, delta_str))

    headers = ("Metric", left.prompt_version, right.prompt_version, "Delta")
    widths = [max(len(headers[i]), *(len(r[i]) for r in rows)) for i in range(4)]
    fmt = f"{{:<{widths[0]}}} | {{:>{widths[1]}}} | {{:>{widths[2]}}} | {{:>{widths[3]}}}"
    divider = f"{'-' * widths[0]}-+-{'-' * widths[1]}-+-{'-' * widths[2]}-+-{'-' * widths[3]}"
    return [fmt.format(*headers), divider, *(fmt.format(*row) for row in rows)]


def format_comparison_report(left: CheckSummary, right: CheckSummary, prompt_diff: str) -> str:
    """Format a side-by-side comparison report for two prompt versions."""
    diff_section = prompt_diff.strip() if prompt_diff and prompt_diff.strip() else "No body differences."

    left_by_id = {c.case_id: c for c in left.cases}
    right_by_id = {c.case_id: c for c in right.cases}
    regressions: list[str] = []
    improvements: list[str] = []
    for case_id in dict.fromkeys([*left_by_id.keys(), *right_by_id.keys()]):
        l_case = left_by_id.get(case_id)
        r_case = right_by_id.get(case_id)
        if l_case is None or r_case is None:
            continue
        if l_case.passed and not r_case.passed:
            reason = r_case.error or r_case.details or "failed"
            regressions.append(f"  - PASS -> FAIL | {case_id}: {reason}")
        elif not l_case.passed and r_case.passed:
            reason = r_case.details or l_case.error or l_case.details or "passed"
            improvements.append(f"  - FAIL -> PASS | {case_id}: {reason}")

    lines = [
        f"=== Prompt Comparison: {left.prompt_ref} vs {right.prompt_ref} ===",
        f"Model: {right.model} | Mode: {right.mode}",
        "",
        "1. Prompt Diff:",
        diff_section,
        "",
        "2. Metrics:",
        *_format_metric_table(left, right),
        "",
        "3. Flipped Cases:",
        f"Regressions (PASS -> FAIL): {len(regressions)}",
        *(regressions or ["  - None"]),
        f"Improvements (FAIL -> PASS): {len(improvements)}",
        *(improvements or ["  - None"]),
    ]
    return "\n".join(lines)
