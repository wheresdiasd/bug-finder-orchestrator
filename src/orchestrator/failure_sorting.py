"""Tell a missing setting or outside service apart from a bug, using only what the page showed."""

from __future__ import annotations

import re
from urllib.parse import urlsplit

from src.sandbox.results import BoundaryType, ReproOutcome, ReproProof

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


def find_setup_block(proof: ReproProof, target_url: str) -> tuple[BoundaryType, str] | None:
    """Return what the page waits for when a missing setting or outside service stops it, else None."""
    evidence = proof.page_evidence
    if evidence is None:
        return None
    alerts = [text for a in evidence.status_and_alerts if _is_visible(a) and (text := str(a.get("text") or "").strip())]
    setting = next((text for text in alerts if _ENV_HINT_RE.search(text)), None)
    if setting:
        return BoundaryType.APP_TO_ENVIRONMENT, f"the page says {setting[:160]!r}"

    site = _origin(target_url)
    calls = [(call.get("url"), call.get("failure")) for call in evidence.failed_requests]
    calls += [
        (call.get("url"), call.get("status"))
        for call in evidence.network_responses
        if isinstance(call.get("status"), int) and call["status"] >= 400
    ]
    outside = next((f"{url} ({why})" for url, why in calls if site and _origin(url) not in (None, site)), None)
    service = next((text for text in alerts if _THIRD_PARTY_HINT_RE.search(text)), None)
    # Only the control this step used counts, so an unrelated disabled button can't hide a bug.
    waiting = "element is not enabled" in (proof.error or "")
    if (outside and (service or waiting)) or (service and waiting):
        found = [f"the page says {service[:160]!r}" if service else "", f"a call to {outside} failed" if outside else ""]
        return BoundaryType.APP_TO_THIRD_PARTY, " and ".join(part for part in found if part)
    return None


def mark_setup_block(proof: ReproProof, target_url: str) -> ReproProof:
    """Mark a failure that comes from the setup, so it is never reported as a bug."""
    if proof.outcome == ReproOutcome.PASSED or (found := find_setup_block(proof, target_url)) is None:
        return proof
    boundary, reason = found
    return proof.model_copy(
        update={
            "outcome": ReproOutcome.BOUNDARY_BLOCKED,
            "blocking_boundary": boundary,
            "error": f"Setup problem ({boundary.value}): {reason}. Original: {proof.error or ''}".strip(),
        }
    )
