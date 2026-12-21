"""Container entrypoint that runs mounted repro.py and exits with strict codes."""

from __future__ import annotations

import importlib.util
import json
import sys
import time
from pathlib import Path
from typing import Any

from playwright.sync_api import ConsoleMessage, Error as PlaywrightError, Response, sync_playwright

EXIT_PASSED = 0
EXIT_ASSERTION_FAILED = 1
EXIT_SCRIPT_ERROR = 2
EXIT_ENV_ERROR = 3

DEFAULT_ACTION_TIMEOUT_MS = 10_000
DEFAULT_NAVIGATION_TIMEOUT_MS = 15_000

ENV_ERROR_MARKERS = (
    "err_connection_refused",
    "err_name_not_resolved",
    "err_empty_response",
    "err_connection_reset",
    "err_address_unreachable",
    "err_internet_disconnected",
)

SCRIPT_ASSERTION_ERROR_MARKERS = (
    "strict mode violation",
    "unknown engine",
    "malformed selector",
    "unexpected token",
)


def _touch_heartbeat(artifacts_dir: Path) -> None:
    try:
        (artifacts_dir / ".heartbeat").write_text(str(time.time()), encoding="utf-8")
    except OSError:
        pass


def _load_repro_fn(script_path: Path) -> Any:
    spec = importlib.util.spec_from_file_location("repro_module", script_path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Could not load module from {script_path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    fn = getattr(module, "repro", None)
    if not callable(fn):
        raise AttributeError("repro.py must define a callable repro(page, target_url).")
    return fn


def _classify_exception(exc: Exception) -> int:
    if isinstance(exc, AssertionError):
        msg = str(exc).lower()
        if any(m in msg for m in SCRIPT_ASSERTION_ERROR_MARKERS):
            return EXIT_SCRIPT_ERROR
        return EXIT_ASSERTION_FAILED
    if isinstance(exc, PlaywrightError) and any(m in str(exc).lower() for m in ENV_ERROR_MARKERS):
        return EXIT_ENV_ERROR
    return EXIT_SCRIPT_ERROR


def run_container_repro(target_url: str, script_path: Path, artifacts_dir: Path) -> int:
    """Execute repro.py in headless Chromium, write artifacts safely, and return exit code."""
    artifacts_dir.mkdir(parents=True, exist_ok=True)
    console_errors: list[dict[str, Any]] = []
    network_errors: list[dict[str, Any]] = []
    error_text: str | None = None
    exit_code = EXIT_ENV_ERROR

    try:
        repro_fn = _load_repro_fn(script_path)
    except Exception as exc:
        (artifacts_dir / "console.json").write_text("[]", encoding="utf-8")
        (artifacts_dir / "network_errors.json").write_text("[]", encoding="utf-8")
        (artifacts_dir / "error.txt").write_text(f"{type(exc).__name__}: {exc}", encoding="utf-8")
        (artifacts_dir / "result.json").write_text(json.dumps({"exit_code": EXIT_SCRIPT_ERROR}), encoding="utf-8")
        return EXIT_SCRIPT_ERROR

    try:
        with sync_playwright() as playwright:
            try:
                browser = playwright.chromium.launch(
                    headless=True, args=["--disable-gpu", "--disable-dev-shm-usage"]
                )
                context = browser.new_context()
                context.tracing.start(screenshots=True, snapshots=True, sources=True)
                page = context.new_page()
                page.set_default_navigation_timeout(DEFAULT_NAVIGATION_TIMEOUT_MS)
                page.set_default_timeout(DEFAULT_ACTION_TIMEOUT_MS)
            except Exception as exc:
                error_text = f"Browser launch failed: {exc}"
                return EXIT_ENV_ERROR

            def _on_console(msg: ConsoleMessage) -> None:
                _touch_heartbeat(artifacts_dir)
                if msg.type == "error":
                    console_errors.append({"type": msg.type, "text": msg.text, "location": msg.location})

            def _on_response(resp: Response) -> None:
                _touch_heartbeat(artifacts_dir)
                if resp.status >= 400:
                    network_errors.append({
                        "url": resp.url, "status": resp.status,
                        "status_text": resp.status_text, "method": resp.request.method,
                    })

            page.on("console", _on_console)
            page.on("pageerror", lambda exc: console_errors.append({"type": "pageerror", "text": str(exc)}))
            page.on("request", lambda _r: _touch_heartbeat(artifacts_dir))
            page.on("response", _on_response)
            page.on("framenavigated", lambda _f: _touch_heartbeat(artifacts_dir))
            page.on("load", lambda _p: _touch_heartbeat(artifacts_dir))
            page.on("domcontentloaded", lambda _p: _touch_heartbeat(artifacts_dir))

            try:
                _touch_heartbeat(artifacts_dir)
                repro_fn(page, target_url)
                exit_code = EXIT_PASSED
            except Exception as exc:
                exit_code = _classify_exception(exc)
                error_text = f"{type(exc).__name__}: {exc}"
                if exit_code in (EXIT_ASSERTION_FAILED, EXIT_SCRIPT_ERROR):
                    try:
                        _touch_heartbeat(artifacts_dir)
                        page.screenshot(
                            path=str(artifacts_dir / "failure.png"),
                            full_page=False,
                            animations="disabled",
                            timeout=5_000,
                        )
                    except Exception as screenshot_exc:
                        sys.stderr.write(f"artifact warning (screenshot): {screenshot_exc}\n")
            finally:
                try:
                    _touch_heartbeat(artifacts_dir)
                    context.tracing.stop(path=str(artifacts_dir / "trace.zip"))
                except Exception as trace_exc:
                    sys.stderr.write(f"artifact warning (trace): {trace_exc}\n")
                for closer in (context.close, browser.close):
                    try:
                        closer()
                    except Exception:
                        pass
    except Exception as exc:
        if error_text is None:
            error_text = f"Playwright runtime error: {exc}"
        exit_code = EXIT_ENV_ERROR
    finally:
        (artifacts_dir / "console.json").write_text(json.dumps(console_errors, indent=2), encoding="utf-8")
        (artifacts_dir / "network_errors.json").write_text(json.dumps(network_errors, indent=2), encoding="utf-8")
        if error_text:
            (artifacts_dir / "error.txt").write_text(error_text, encoding="utf-8")
        (artifacts_dir / "result.json").write_text(json.dumps({"exit_code": exit_code}), encoding="utf-8")

    return exit_code


def main(argv: list[str] | None = None) -> int:
    args = argv if argv is not None else sys.argv[1:]
    if len(args) != 3:
        sys.stderr.write("Usage: container_entry.py <target_url> <script_path> <artifacts_dir>\n")
        return EXIT_ENV_ERROR
    return run_container_repro(args[0], Path(args[1]), Path(args[2]))


if __name__ == "__main__":
    raise SystemExit(main())
