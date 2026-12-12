"""Headless Playwright reproduction runner with trace and error artifact capture."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Callable

from playwright.sync_api import Browser, ConsoleMessage, Error as PlaywrightError, Page, Playwright, Response, sync_playwright


def _launch_browser(playwright: Playwright, browser_channel: str | None) -> Browser:
    """Launch headless Chromium, falling back to system Chrome if bundled binary is absent."""
    args = ["--disable-gpu"]
    if browser_channel:
        return playwright.chromium.launch(headless=True, channel=browser_channel, args=args)
    try:
        return playwright.chromium.launch(headless=True, args=args)
    except PlaywrightError as exc:
        if "executable" not in str(exc).lower():
            raise
        return playwright.chromium.launch(headless=True, channel="chrome", args=args)


def run_repro(
    target_url: str,
    artifacts_dir: str | Path,
    repro_fn: Callable[[Page, str], None],
    browser_channel: str | None = None,
) -> dict[str, Any]:
    """Run a Playwright repro function and persist console, network, screenshot, and trace."""
    out_dir = Path(artifacts_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    paths = {
        "console": out_dir / "console.json",
        "network": out_dir / "network_errors.json",
        "failure": out_dir / "failure.png",
        "trace": out_dir / "trace.zip",
    }
    console_errors: list[dict[str, Any]] = []
    network_errors: list[dict[str, Any]] = []
    passed, error = False, None

    def _on_console(msg: ConsoleMessage) -> None:
        if msg.type == "error":
            console_errors.append({"type": msg.type, "text": msg.text, "location": msg.location})

    def _on_response(resp: Response) -> None:
        if resp.status >= 400:
            network_errors.append({
                "url": resp.url,
                "status": resp.status,
                "status_text": resp.status_text,
                "method": resp.request.method,
            })

    with sync_playwright() as playwright:
        browser = _launch_browser(playwright, browser_channel)
        context = browser.new_context()
        context.tracing.start(screenshots=True, snapshots=True, sources=True)
        page = context.new_page()
        page.on("console", _on_console)
        page.on("pageerror", lambda exc: console_errors.append({"type": "pageerror", "text": str(exc)}))
        page.on("response", _on_response)
        try:
            repro_fn(page, target_url)
            passed = True
        except Exception as exc:
            error = str(exc)
            page.screenshot(path=str(paths["failure"]), full_page=True)
        finally:
            context.tracing.stop(path=str(paths["trace"]))
            paths["console"].write_text(json.dumps(console_errors, indent=2), encoding="utf-8")
            paths["network"].write_text(json.dumps(network_errors, indent=2), encoding="utf-8")
            context.close()
            browser.close()

    return {
        "passed": passed,
        "error": error,
        "artifacts_dir": str(out_dir),
        "console_path": str(paths["console"]),
        "network_errors_path": str(paths["network"]),
        "failure_screenshot_path": str(paths["failure"]) if paths["failure"].exists() else None,
        "trace_path": str(paths["trace"]),
    }
