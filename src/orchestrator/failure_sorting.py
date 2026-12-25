"""Deterministic sorting of reproduction failures and external boundary blocks."""

from __future__ import annotations

import re
from urllib.parse import urlsplit

from src.orchestrator.stage2_schemas import AttemptReflection, InvestigationSummary
from src.sandbox.results import BoundaryType, ReproOutcome, ReproProof
from src.sandbox.script_validator import is_precondition_assertion

_UUID_RE = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
_LINE_RE = re.compile(r"\bline\s+\d+(?:\s*,?\s*(?:col(?:umn)?|char)\s+\d+)?\b")
_COLON_NUM_RE = re.compile(r"(?<=\w):\d+(?::\d+)?\b")
_ABS_PATH_RE = re.compile(r"(?:^|(?<=[\s(\[\"':,]))(?:[a-z]:\\|/(?:[\w.\-]+/)+)[\w.\-]+")
_DURATION_RE = re.compile(r"\b\d+(?:\.\d+)?\s*(?:ms|milliseconds?|s|sec(?:onds?)?)\b")
_TIMEOUT_NUM_RE = re.compile(r"\b(timeout[\s=:]+)\d+(?:\.\d+)?\b")

_ENV_HINT_RE = re.compile(
    r"\b(?:not configured|unconfigured|missing (?:api )?key|missing credentials?|missing env(?:ironment)?(?: var(?:iable)?)?"
    r"|(?:api key|env(?:ironment)? var(?:iable)?|credentials?) (?:is |are |was |were )?"
    r"(?:missing|not set|not found|invalid|required|unavailable))\b",
    re.IGNORECASE,
)
_THIRD_PARTY_HINT_RE = re.compile(
    r"\b(?:could not load|couldn't load|failed to load|unavailable|not available"
    r"|(?:verification|captcha|external service|request|script) (?:has |is |was )?(?:failed|blocked|error|timed out))\b",
    re.IGNORECASE,
)


def normalize_error_signature(error: str | None) -> str:
    """Normalize transient details from an error message so repeated failures match."""
    if not error:
        return ""
    text = error.lower()
    text = _UUID_RE.sub("<uuid>", text)
    text = _LINE_RE.sub("line <n>", text)
    text = _COLON_NUM_RE.sub(":<n>", text)
    text = _ABS_PATH_RE.sub("<path>", text)
    text = _DURATION_RE.sub("<time>", text)
    text = _TIMEOUT_NUM_RE.sub(r"\1<time>", text)
    return re.sub(r"\s+", " ", text).strip()


def _origin(url: str | None) -> tuple[str, str, int] | None:
    if not url or not isinstance(url, str):
        return None
    try:
        parsed = urlsplit(url)
    except ValueError:
        return None
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        return None
    port = parsed.port if parsed.port is not None else (443 if parsed.scheme == "https" else 80)
    return (parsed.scheme.lower(), parsed.hostname.lower(), port)


def _is_visible(entry: dict[str, object]) -> bool:
    return entry.get("visible", True) is True


def _is_disabled(control: dict[str, object]) -> bool:
    return control.get("disabled") is True or str(control.get("aria_disabled", "")).lower() == "true"


def _control_label(control: dict[str, object]) -> str:
    return str(control.get("name") or control.get("role") or control.get("tag") or "control")


def _script_uses(control: dict[str, object], repro_code: str) -> bool:
    name = str(control.get("name") or "").strip().lower()
    return bool(name) and name in repro_code.lower()


def _promote_boundary_block(proof: ReproProof, boundary: BoundaryType, reason: str) -> ReproProof:
    return proof.model_copy(
        update={
            "outcome": ReproOutcome.BOUNDARY_BLOCKED,
            "blocking_boundary": boundary,
            "error": f"Boundary block ({boundary.value}): {reason}. Original: {proof.error or ''}".strip(),
        }
    )


def detect_boundary_block(
    proof: ReproProof,
    target_url: str,
    investigation: InvestigationSummary,
    reflection: AttemptReflection | None = None,
    *,
    repro_code: str | None = None,
) -> tuple[BoundaryType | None, str | None]:
    """Return (BoundaryType, reason) when evidence indicates an external or env block.

    Pass repro_code when a real post-action assertion failed. Disabled controls then count only
    if the script uses them, so an unrelated disabled button cannot hide a reproduced bug.
    """
    target_origin = _origin(target_url)
    evidence = proof.page_evidence

    cross_origin_failures: list[str] = []
    disabled_controls: list[str] = []
    alert_texts: list[str] = []

    if evidence is not None:
        for req in evidence.failed_requests:
            req_url = req.get("url")
            req_origin = _origin(req_url)
            if target_origin and req_origin and req_origin != target_origin:
                cross_origin_failures.append(str(req_url))
        for resp in evidence.network_responses:
            status = resp.get("status")
            resp_url = resp.get("url")
            resp_origin = _origin(resp_url)
            if isinstance(status, int) and status >= 400 and target_origin and resp_origin and resp_origin != target_origin:
                cross_origin_failures.append(f"{status} {resp_url}")

        for ctrl in evidence.interactive_controls:
            if _is_visible(ctrl) and _is_disabled(ctrl) and (repro_code is None or _script_uses(ctrl, repro_code)):
                disabled_controls.append(_control_label(ctrl))

        for alert in evidence.status_and_alerts:
            if not _is_visible(alert):
                continue
            text = str(alert.get("text") or "").strip()
            if text:
                alert_texts.append(text)

    env_alert = next((t for t in alert_texts if _ENV_HINT_RE.search(t)), None)
    if env_alert:
        return BoundaryType.APP_TO_ENVIRONMENT, f"Environment/config alert: {env_alert[:160]}"
    if reflection and reflection.is_boundary_block and reflection.stopped_at_boundary == "app_to_environment":
        return BoundaryType.APP_TO_ENVIRONMENT, reflection.likely_cause or "Reflection diagnosed environment block."

    tp_alert = next((t for t in alert_texts if _THIRD_PARTY_HINT_RE.search(t)), None)
    if cross_origin_failures and (disabled_controls or tp_alert):
        detail = f"cross-origin request failed ({cross_origin_failures[0]})"
        if disabled_controls:
            detail += f" with disabled control ({disabled_controls[0]})"
        elif tp_alert:
            detail += f" with alert ({tp_alert[:120]})"
        return BoundaryType.APP_TO_THIRD_PARTY, detail

    if tp_alert and disabled_controls:
        return (
            BoundaryType.APP_TO_THIRD_PARTY,
            f"Third-party unavailability alert ({tp_alert[:120]}) with disabled control ({disabled_controls[0]})",
        )

    if reflection and reflection.is_boundary_block and reflection.stopped_at_boundary == "app_to_third_party":
        has_inv_tp = bool(
            investigation.findings
            and any(b.boundary == BoundaryType.APP_TO_THIRD_PARTY for b in investigation.findings.boundaries_crossed)
        )
        if cross_origin_failures or disabled_controls or tp_alert or proof.console_errors or has_inv_tp:
            return BoundaryType.APP_TO_THIRD_PARTY, reflection.likely_cause or "Reflection diagnosed third-party block."

    return None, None


def sort_attempt_failure(
    proof: ReproProof,
    repro_code: str,
    target_url: str,
    investigation: InvestigationSummary,
    reflection: AttemptReflection | None = None,
) -> ReproProof:
    """Reclassify precondition assertions and boundary-blocked failures deterministically."""
    if proof.outcome == ReproOutcome.PASSED:
        return proof

    if proof.outcome == ReproOutcome.ASSERTION_FAILED:
        is_precondition = is_precondition_assertion(repro_code, proof.failing_line)
        boundary, reason = detect_boundary_block(
            proof, target_url, investigation, reflection, repro_code=None if is_precondition else repro_code
        )
        if boundary is not None and reason is not None:
            return _promote_boundary_block(proof, boundary, reason)
        if is_precondition:
            return proof.model_copy(
                update={
                    "outcome": ReproOutcome.SCRIPT_ERROR,
                    "error": (
                        "Precondition assertion failed before the user action and does NOT count as bug reproduction. "
                        f"Original: {proof.error or ''}"
                    ).strip(),
                }
            )
        return proof

    if proof.outcome in (ReproOutcome.SCRIPT_ERROR, ReproOutcome.ENV_ERROR):
        boundary, reason = detect_boundary_block(proof, target_url, investigation, reflection)
        if boundary is not None and reason is not None:
            return _promote_boundary_block(proof, boundary, reason)

    return proof
