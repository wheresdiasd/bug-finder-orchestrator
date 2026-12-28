"""Message builders for Stage 2: plan the page steps, judge a failed step, and find its code."""

from __future__ import annotations

import json
from typing import Any

from langchain_core.messages import HumanMessage, SystemMessage

from src.orchestrator.gates import Stage2Result
from src.orchestrator.schemas import BugIntent
from src.orchestrator.stage2_schemas import DiagnosticReport, WayResult
from src.sandbox.results import PageEvidence

INVESTIGATE_SUMMARIZE_INSTRUCTION = (
    "Give the code behind the failed step as CodeCause. Copy each quote exactly from a file you opened. "
    "If the mistake is missing code, quote the line next to where it belongs."
)

_MAX_ERROR_CHARS = 2000
_MAX_ARIA_CHARS = 6000
_MAX_SNIPPET_CHARS = 300


def _truncate(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    return f"{text[:limit]}\n...[truncated {len(text) - limit} chars]"


def _is_visible(entry: dict[str, Any]) -> bool:
    return entry.get("visible", True) is True


def _format_page_evidence(
    evidence: PageEvidence | None,
    *,
    aria_limit: int = _MAX_ARIA_CHARS,
) -> str:
    if not evidence:
        return ""
    data = evidence.model_dump(mode="json")
    lines: list[str] = []
    if data.get("page_url"):
        lines.append(f"url: {data['page_url']}")
    if data.get("page_title"):
        lines.append(f"title: {data['page_title']}")

    controls = [c for c in (data.get("interactive_controls") or []) if _is_visible(c)]
    flagged = [
        c
        for c in controls
        if c.get("disabled")
        or str(c.get("aria_disabled", "")).lower() == "true"
        or str(c.get("aria_invalid", "")).lower() == "true"
    ]
    if flagged:
        lines.append("disabled_or_invalid_controls:")
        for ctrl in flagged[:15]:
            lines.append(f"  - {json.dumps(ctrl, ensure_ascii=False)}")
    elif controls:
        lines.append(f"interactive_controls_count: {len(controls)}")

    alerts = [alert for alert in (data.get("status_and_alerts") or []) if _is_visible(alert)]
    if alerts:
        lines.append("status_and_alerts:")
        for alert in alerts[:10]:
            lines.append(f"  - {json.dumps(alert, ensure_ascii=False)}")

    failed_reqs = data.get("failed_requests") or []
    if failed_reqs:
        lines.append("failed_requests:")
        for req in failed_reqs[:10]:
            lines.append(f"  - {json.dumps(req, ensure_ascii=False)}")

    responses = data.get("network_responses") or []
    if responses:
        lines.append("network_responses:")
        for resp in responses[:10]:
            entry = dict(resp)
            if isinstance(entry.get("body_snippet"), str):
                entry["body_snippet"] = _truncate(entry["body_snippet"], _MAX_SNIPPET_CHARS)
            lines.append(f"  - {json.dumps(entry, ensure_ascii=False)}")

    aria = data.get("aria_snapshot")
    if aria:
        lines.append(f"aria_snapshot:\n{_truncate(str(aria), aria_limit)}")

    return "\n".join(lines)


def _what_failed(shown: WayResult) -> str:
    proof = shown.proof
    parts = [shown.describe(), f"Error:\n{_truncate(proof.error or '(none)', _MAX_ERROR_CHARS)}"]
    if proof.console_errors:
        parts.append(f"Console errors:\n{json.dumps(proof.console_errors[:10], ensure_ascii=False)}")
    if proof.network_errors:
        parts.append(f"Failed network calls:\n{json.dumps(proof.network_errors[:10], ensure_ascii=False)}")
    if page := _format_page_evidence(proof.page_evidence):
        parts.append(f"The page after the step failed:\n{page}")
    return "\n\n".join(parts)


def _report(report_text: str, intent: BugIntent) -> str:
    return f"Bug report:\n{report_text}\n\nBugIntent:\n{intent.model_dump_json(indent=2)}"


# Without this, models guess a folder such as /workspace and spend the search budget on it.
REPO_PATH_NOTE = (
    "File tool paths start at the repository root, which is `/`. For example, `src/App.tsx` in "
    "the docs is `/src/App.tsx`. Do not add any other folder in front."
)


def build_page_plan_messages(
    system_prompt: str,
    report_text: str,
    intent: BugIntent,
    feature_map: str,
    *,
    rejected: Stage2Result | None = None,
    problem: str | None = None,
) -> list[SystemMessage | HumanMessage]:
    """Build messages to plan the page steps, or to correct a plan that was wrong."""
    # The map comes first and never changes between calls, so providers can reuse it.
    parts = [f"Feature map:\n{feature_map}", _report(report_text, intent)]
    if rejected and rejected.shown:
        tried = "\n".join(rejected.tried)
        parts.append(
            "Your last steps failed, but not in a way that shows the reported bug:\n"
            f"{rejected.wrong_steps_because}\n\nWhat was tried:\n{tried}\n\n{_what_failed(rejected.shown)}\n\n"
            "Give one corrected plan for the behavior the user expected. If that behavior works, the new "
            "steps should pass. Do not look for another way to make a step fail."
        )
    if problem:
        parts.append(f"Your last plan can't run: {problem}. Give a corrected plan.")
    return [SystemMessage(content=system_prompt), HumanMessage(content="\n\n".join(parts))]


def build_investigate_user_message(
    intent: BugIntent, shown: WayResult, diagnosis: DiagnosticReport, tried: list[str], *, max_turns: int
) -> HumanMessage:
    """Tell the read-only search agent which step failed and what the page showed."""
    parts = [
        f"BugIntent:\n{intent.model_dump_json(indent=2)}",
        "Every way into the feature that was tried in a real browser:\n" + "\n".join(tried),
        f"Find the code behind this failure:\n{_what_failed(shown)}",
        f"What the reviewer saw:\n{diagnosis.evidence_summary}",
        REPO_PATH_NOTE,
        f"Search budget: at most {max_turns} turns. Open several files in one turn.",
    ]
    return HumanMessage(content="\n\n".join(parts))


def build_classify_diagnosis_messages(
    system_prompt: str, report_text: str, intent: BugIntent, feature_map: str, tried: list[str], shown: WayResult
) -> list[SystemMessage | HumanMessage]:
    """Build messages to judge whether the failed step is the reported bug."""
    parts = [
        f"Feature map:\n{feature_map or '(none)'}",
        _report(report_text, intent),
        "Every way that was tried:\n" + "\n".join(tried),
        f"The browser test that failed:\n{shown.script}",
        f"Failed line: {shown.proof.failing_statement}",
        f"What failed:\n{_what_failed(shown)}",
    ]
    return [SystemMessage(content=system_prompt), HumanMessage(content="\n\n".join(parts))]


def build_quote_problem_message(problems: list[str]) -> HumanMessage:
    """Tell the code search why its quotes were rejected, so it can answer once more."""
    listed = "\n".join(f"- {problem}" for problem in problems)
    return HumanMessage(content=(
        f"Your quotes could not be confirmed:\n{listed}\n\n"
        "Give the CodeCause again. Quote a longer line from the same piece of code, copied exactly from a file you opened. "
        "Leave `causes` empty if you can't quote the code."
    ))
