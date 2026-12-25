"""Message builders for Stage 2 investigate, reproduce, reflect, and classify."""

from __future__ import annotations

import json
from typing import Any

from langchain_core.messages import HumanMessage, SystemMessage

from src.orchestrator.schemas import BugIntent
from src.orchestrator.stage2_schemas import AttemptReflection, InvestigationSummary, RetryAttemptRecord
from src.sandbox.results import PageEvidence, ReproProof

INVESTIGATE_SUMMARIZE_INSTRUCTION = (
    "Summarize your verified codebase findings as InvestigationSummary."
)

_MAX_ERROR_CHARS = 800
_MAX_CODE_CHARS = 1500
_MAX_ARIA_HISTORY_CHARS = 1000
_MAX_ARIA_REFLECT_CHARS = 2500
_MAX_SNIPPET_CHARS = 300


def _truncate(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    return f"{text[:limit]}\n...[truncated {len(text) - limit} chars]"


def _as_dict(value: Any) -> dict[str, Any]:
    if hasattr(value, "model_dump"):
        return value.model_dump(mode="json")
    return dict(value)


def _is_visible(entry: dict[str, Any]) -> bool:
    return entry.get("visible", True) is True


def _format_page_evidence(
    evidence: PageEvidence | dict[str, Any] | None,
    *,
    aria_limit: int = _MAX_ARIA_HISTORY_CHARS,
) -> str:
    if not evidence:
        return ""
    data = _as_dict(evidence)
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


def _format_retry_history(
    retry_history: list[RetryAttemptRecord | dict[str, Any]],
    *,
    max_code_chars: int = _MAX_CODE_CHARS,
    aria_limit: int = _MAX_ARIA_HISTORY_CHARS,
) -> str:
    blocks: list[str] = []
    for raw in retry_history:
        rec = _as_dict(raw)
        header = (
            f"Attempt {rec.get('attempt', '?')} "
            f"(outcome={rec.get('outcome')}, exit_code={rec.get('exit_code')}"
        )
        if rec.get("model_used"):
            header += f", model={rec['model_used']}"
        header += "):"
        lines = [header]
        if rec.get("script_summary"):
            lines.append(f"summary: {rec['script_summary']}")
        if rec.get("script_code"):
            lines.append(f"script_code:\n{_truncate(str(rec['script_code']), max_code_chars)}")
        if rec.get("error"):
            lines.append(f"error: {_truncate(str(rec['error']), _MAX_ERROR_CHARS)}")
        if rec.get("error_signature"):
            lines.append(f"error_signature: {rec['error_signature']}")
        ev_text = _format_page_evidence(rec.get("page_evidence"), aria_limit=aria_limit)
        if ev_text:
            lines.append(f"page_evidence:\n{ev_text}")
        if rec.get("reflection"):
            lines.append(f"reflection: {json.dumps(_as_dict(rec['reflection']), ensure_ascii=False)}")
        blocks.append("\n".join(lines))
    return "\n\n".join(blocks)


# Without this, models guess a folder such as /workspace and spend the search budget on it.
REPO_PATH_NOTE = (
    "File tool paths start at the repository root, which is `/`. For example, `src/App.tsx` in "
    "the docs is `/src/App.tsx`. Do not add any other folder in front."
)


def build_investigate_user_message(
    intent: BugIntent,
    feature_map: str = "",
    feature_map_path: str | None = None,
    *,
    max_turns: int | None = None,
) -> HumanMessage:
    """Build the initial HumanMessage for the read-only investigation agent."""
    parts = [
        f"BugIntent:\n{intent.model_dump_json(indent=2)}",
        REPO_PATH_NOTE,
    ]
    if feature_map.strip():
        fm_header = f"feature_map.md ({feature_map_path}):" if feature_map_path else "feature_map.md:"
        parts.append(f"{fm_header}\n{feature_map}")
    if max_turns is not None:
        parts.append(
            f"Search budget: at most {max_turns} tool-call turns; stop as soon as you verify "
            "the relevant files, selectors, form fields, and boundaries."
        )
    return HumanMessage(content="\n\n".join(parts))


def build_repro_script_messages(
    system_prompt: str,
    intent: BugIntent,
    investigation: InvestigationSummary,
    prior_error: str | None = None,
    retry_history: list[RetryAttemptRecord | dict[str, Any]] | None = None,
    reflection: AttemptReflection | dict[str, Any] | None = None,
) -> list[SystemMessage | HumanMessage]:
    """Build messages to generate or refine Playwright repro.py source."""
    parts = [
        f"BugIntent:\n{intent.model_dump_json(indent=2)}",
        f"InvestigationSummary:\n{investigation.model_dump_json(indent=2)}",
    ]
    if retry_history:
        parts.append(
            "Retry history from previous failed attempts (do not repeat failed approaches):\n"
            + _format_retry_history(retry_history)
        )
    if reflection:
        refl_json = json.dumps(_as_dict(reflection), indent=2, ensure_ascii=False)
        parts.append(f"Latest AttemptReflection:\n{refl_json}")
    if prior_error:
        parts.append(
            "Previous repro.py attempt exited with script_error (not an assertion failure). "
            f"Fix the script error or locator:\n{prior_error}"
        )
    return [SystemMessage(content=system_prompt), HumanMessage(content="\n\n".join(parts))]


def build_reflect_failure_messages(
    system_prompt: str,
    intent: BugIntent,
    investigation: InvestigationSummary,
    proof: ReproProof,
    script_code: str,
    retry_history: list[RetryAttemptRecord | dict[str, Any]] | None = None,
) -> list[SystemMessage | HumanMessage]:
    """Build messages to reflect on a failed reproduction attempt with page evidence."""
    proof_meta = {
        "attempt": proof.attempt,
        "outcome": proof.outcome.value,
        "exit_code": proof.exit_code,
        "failing_line": proof.failing_line,
        "failing_statement": proof.failing_statement,
        "blocking_boundary": proof.blocking_boundary.value if proof.blocking_boundary else None,
        "error": _truncate(proof.error, _MAX_ERROR_CHARS) if proof.error else None,
        "console_errors": proof.console_errors[:10],
        "network_errors": proof.network_errors[:10],
    }
    parts = [
        f"BugIntent:\n{intent.model_dump_json(indent=2)}",
        f"InvestigationSummary:\n{investigation.model_dump_json(indent=2)}",
        f"Failed repro.py (attempt {proof.attempt}):\n{script_code}",
        f"ReproProof summary:\n{json.dumps(proof_meta, indent=2, ensure_ascii=False)}",
    ]
    ev_text = _format_page_evidence(proof.page_evidence, aria_limit=_MAX_ARIA_REFLECT_CHARS)
    if ev_text:
        parts.append(f"Captured page_evidence:\n{ev_text}")
    if retry_history:
        parts.append(
            "Earlier retry_history:\n"
            + _format_retry_history(retry_history, max_code_chars=600, aria_limit=500)
        )
    return [SystemMessage(content=system_prompt), HumanMessage(content="\n\n".join(parts))]


def build_classify_diagnosis_messages(
    system_prompt: str,
    intent: BugIntent,
    investigation: InvestigationSummary,
    proof: ReproProof,
    script_code: str,
) -> list[SystemMessage | HumanMessage]:
    """Build messages for evidence-based triage classification."""
    user_text = (
        f"BugIntent:\n{intent.model_dump_json(indent=2)}\n\n"
        f"InvestigationSummary:\n{investigation.model_dump_json(indent=2)}\n\n"
        f"repro.py that ran:\n{script_code or '(not available)'}\n\n"
        f"ReproProof:\n{proof.model_dump_json(indent=2)}"
    )
    return [SystemMessage(content=system_prompt), HumanMessage(content=user_text)]
