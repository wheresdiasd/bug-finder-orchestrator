"""Step B: execute declarative Playwright ReproPlans with selector-error retries."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urljoin

from playwright.sync_api import Error as PlaywrightError, Page

from src.orchestrator.schemas import BugIntent
from src.orchestrator.stage2_prompts import build_step_b_messages
from src.orchestrator.stage2_schemas import InvestigationSummary, ReproPlan, ReproStep
from src.sandbox.runner import run_repro

MAX_LOG_ITEMS = 15


class ReproAssertionError(AssertionError):
    """Raised when an assertion step fails, proving the bug reproduced."""


def _selector(step: ReproStep) -> str:
    if not step.selector:
        raise ValueError(f"Step action {step.action!r} requires a selector.")
    return step.selector


def _assert_visible(page: Page, _url: str, step: ReproStep) -> None:
    sel = _selector(step)
    try:
        page.locator(sel).first.wait_for(state="visible", timeout=step.timeout_ms)
    except PlaywrightError as exc:
        raise ReproAssertionError(f"Expected visible selector {sel!r}") from exc


def _assert_text(page: Page, _url: str, step: ReproStep) -> None:
    sel = _selector(step)
    try:
        loc = page.locator(sel).first
        loc.wait_for(state="visible", timeout=step.timeout_ms)
        actual = loc.inner_text(timeout=step.timeout_ms)
    except PlaywrightError as exc:
        raise ReproAssertionError(f"Expected text {step.value!r} in {sel!r}, element not visible") from exc
    if (step.value or "") not in actual:
        raise ReproAssertionError(f"Expected {step.value!r} in {sel!r}, got {actual!r}")


def _assert_url_contains(page: Page, _url: str, step: ReproStep) -> None:
    expected = step.value or ""
    if expected not in page.url:
        raise ReproAssertionError(f"Expected URL to contain {expected!r}, got {page.url!r}")


STEP_HANDLERS: dict[str, Callable[[Page, str, ReproStep], None]] = {
    "goto": lambda page, url, step: page.goto(urljoin(url, step.value or "/"), wait_until="domcontentloaded", timeout=max(step.timeout_ms, 10000)),
    "scroll": lambda page, _url, step: page.evaluate("(y) => window.scrollTo(0, y)", int(step.value or "600")),
    "click": lambda page, _url, step: page.locator(_selector(step)).first.click(timeout=step.timeout_ms),
    "fill": lambda page, _url, step: page.locator(_selector(step)).first.fill(step.value or "", timeout=step.timeout_ms),
    "press": lambda page, _url, step: page.locator(_selector(step)).first.press(step.value or "Enter", timeout=step.timeout_ms),
    "wait_ms": lambda page, _url, step: page.wait_for_timeout(int(step.value or "500")),
    "assert_visible": _assert_visible,
    "assert_text": _assert_text,
    "assert_url_contains": _assert_url_contains,
}


def execute_repro_steps(page: Page, target_url: str, plan: ReproPlan) -> None:
    """Execute declarative ReproSteps against a Playwright page."""
    for step in plan.steps:
        STEP_HANDLERS[step.action](page, target_url, step)


def _read_json_list(path_str: str | None) -> list[Any]:
    if not path_str or not Path(path_str).is_file():
        return []
    data = json.loads(Path(path_str).read_text(encoding="utf-8"))
    return data[:MAX_LOG_ITEMS] if isinstance(data, list) else []


def run_repro_plan(
    target_url: str,
    artifacts_dir: str | Path,
    plan: ReproPlan,
    runner_fn: Callable[..., dict[str, Any]] = run_repro,
) -> dict[str, Any]:
    """Save ReproPlan, run it via Playwright, and classify the outcome."""
    out_dir = Path(artifacts_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    plan_path = out_dir / "repro_plan.json"
    plan_path.write_text(plan.model_dump_json(indent=2), encoding="utf-8")

    failure_kind: str | None = None

    def _run(page: Page, url: str) -> None:
        nonlocal failure_kind
        try:
            execute_repro_steps(page, url, plan)
        except ReproAssertionError:
            failure_kind = "assertion_failed"
            raise
        except Exception:
            failure_kind = "script_error"
            raise

    raw = runner_fn(target_url, out_dir, _run)
    outcome = "passed" if raw["passed"] else (failure_kind or "assertion_failed")
    return {
        "outcome": outcome,
        "passed": raw["passed"],
        "error": raw.get("error"),
        "repro_plan_path": str(plan_path),
        "artifacts_dir": raw.get("artifacts_dir", str(out_dir)),
        "failure_screenshot_path": raw.get("failure_screenshot_path"),
        "trace_path": raw.get("trace_path"),
        "console_errors": _read_json_list(raw.get("console_path")),
        "network_errors": _read_json_list(raw.get("network_errors_path")),
    }


def execute_repro_with_retries(
    intent: BugIntent,
    investigation: InvestigationSummary,
    target_url: str,
    artifacts_dir: str | Path,
    llm: Any,
    max_retries: int = 2,
    runner_fn: Callable[..., dict[str, Any]] = run_repro,
) -> dict[str, Any]:
    """Generate and run a ReproPlan, retrying only on selector or script errors."""
    prior_error: str | None = None
    proof: dict[str, Any] = {}
    for attempt in range(1, max_retries + 2):
        plan = llm.with_structured_output(ReproPlan).invoke(
            build_step_b_messages(intent, investigation, prior_error=prior_error)
        )
        if plan is None:
            raise RuntimeError("Stage 2 Step B returned no structured ReproPlan.")
        proof = run_repro_plan(target_url, artifacts_dir, plan, runner_fn=runner_fn)
        proof["attempts"] = attempt
        if proof["outcome"] != "script_error":
            return proof
        prior_error = proof.get("error") or "Unknown script error"
    return proof
