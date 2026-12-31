"""Container entrypoint that interprets mounted check.json and exits with strict codes."""

from __future__ import annotations

import json
import os
import re
import sys
import time
from pathlib import Path
from typing import assert_never
from urllib.parse import urljoin

from playwright.sync_api import (
    Browser,
    ConsoleMessage,
    Error as PlaywrightError,
    Locator,
    Page,
    Playwright,
    Request,
    Response,
    TimeoutError as PlaywrightTimeoutError,
    expect,
    sync_playwright,
)

from src.sandbox.check_spec import (
    MAX_CHECK_BYTES,
    CheckSpec,
    CheckStep,
    InvalidCheckSpecError,
    StepAction,
    parse_check_spec,
)

EXIT_PASSED = 0
EXIT_ASSERTION_FAILED = 1
EXIT_SCRIPT_ERROR = 2
EXIT_ENV_ERROR = 3
EXIT_SETUP_BLOCKED = 4

DEFAULT_ACTION_TIMEOUT_MS = 10_000
DEFAULT_NAVIGATION_TIMEOUT_MS = 15_000
CHECK_TIMEOUT_MS = 10_000
NETWORKIDLE_TIMEOUT_MS = 8_000

MAX_FAILED_REQUESTS = 25
MAX_NETWORK_RESPONSES = 25
MAX_RESPONSE_BODY_SNIPPET = 500
MAX_ARIA_SNAPSHOT_CHARS = 6000
MAX_INTERACTIVE_CONTROLS = 40
MAX_STATUS_ALERTS = 20

TEXT_CONTENT_TYPE_MARKERS = (
    "text/",
    "json",
    "xml",
    "javascript",
    "x-www-form-urlencoded",
    "problem+",
)
BINARY_CONTENT_TYPE_PREFIXES = ("image/", "audio/", "video/", "font/")
BINARY_CONTENT_TYPE_SUBSTRINGS = ("octet-stream", "application/pdf", "application/zip")

_IS_VISIBLE_JS = """  const isVisible = (el) => {
    if (el.closest('dialog:not([open]), [hidden], [aria-hidden="true"]')) return false;
    const style = window.getComputedStyle(el);
    if (style.display === "none" || style.visibility === "hidden") return false;
    const rect = el.getBoundingClientRect();
    return rect.width > 0 && rect.height > 0;
  };"""

INTERACTIVE_CONTROLS_JS = """(maxItems) => {
  const selector = 'button, input, textarea, select, a, [role="button"], [role="dialog"]';
  const collapse = (val, limit) => (val || "").replace(/\\s+/g, " ").trim().slice(0, limit);
  const textById = (id) => {
    const ref = id ? document.getElementById(id) : null;
    return ref ? collapse(ref.innerText || ref.textContent, 240) : "";
  };
  const labelText = (el) => {
    const ariaLabel = el.getAttribute("aria-label");
    if (ariaLabel) return collapse(ariaLabel, 160);
    const labelledBy = el.getAttribute("aria-labelledby");
    if (labelledBy) {
      const joined = labelledBy.split(/\\s+/).map(textById).filter(Boolean).join(" ");
      if (joined) return collapse(joined, 160);
    }
    if (el.id) {
      const lbl = document.querySelector(`label[for="${CSS.escape(el.id)}"]`);
      if (lbl) return collapse(lbl.innerText || lbl.textContent, 160);
    }
    const parentLabel = el.closest("label");
    if (parentLabel) return collapse(parentLabel.innerText || parentLabel.textContent, 160);
    if (el.getAttribute("placeholder")) return collapse(el.getAttribute("placeholder"), 160);
    if (el.getAttribute("title")) return collapse(el.getAttribute("title"), 160);
    const txt = collapse(el.innerText || el.textContent, 160);
    if (txt) return txt;
    if (el.tagName === "INPUT" && ["button", "submit", "reset"].includes((el.type || "").toLowerCase())) {
      return collapse(el.value, 160);
    }
    return "";
  };
""" + _IS_VISIBLE_JS + """
  const out = [];
  for (const el of document.querySelectorAll(selector)) {
    if (out.length >= maxItems) break;
    const describedBy = el.getAttribute("aria-describedby");
    let describedText = null;
    if (describedBy) {
      const joined = describedBy.split(/\\s+/).map(textById).filter(Boolean).join(" ");
      describedText = joined ? collapse(joined, 240) : null;
    }
    let disabled = Boolean(el.disabled || el.hasAttribute("disabled"));
    try {
      if (!disabled && el.matches(":disabled")) disabled = true;
    } catch (_err) {
      // ignore unsupported pseudo-class errors
    }
    out.push({
      tag: el.tagName.toLowerCase(),
      role: el.getAttribute("role") || null,
      name: labelText(el) || null,
      disabled,
      aria_disabled: el.getAttribute("aria-disabled"),
      aria_invalid: el.getAttribute("aria-invalid"),
      aria_describedby_text: describedText,
      visible: isVisible(el),
    });
  }
  return out;
}"""

STATUS_AND_ALERTS_JS = """(maxItems) => {
  const selector = '[role="alert"], [role="status"], [aria-live]';
  const collapse = (val, limit) => (val || "").replace(/\\s+/g, " ").trim().slice(0, limit);
""" + _IS_VISIBLE_JS + """
  const visibleItems = [];
  const hiddenItems = [];
  for (const el of document.querySelectorAll(selector)) {
    const visible = isVisible(el);
    const entry = {
      role: el.getAttribute("role") || null,
      aria_live: el.getAttribute("aria-live") || null,
      text: collapse(el.innerText || el.textContent, 300),
      visible,
    };
    if (visible) {
      visibleItems.push(entry);
      if (visibleItems.length >= maxItems) break;
    } else if (hiddenItems.length < maxItems) {
      hiddenItems.push(entry);
    }
  }
  return visibleItems.concat(hiddenItems).slice(0, maxItems);
}"""

# Cloudflare's published test values: the sandbox has no internet, so the bot check is simulated.
# Only this one third-party script is replaced. The site's own form and API run unchanged.
TURNSTILE_SCRIPT_URL = "https://challenges.cloudflare.com/turnstile/v0/api.js*"
TURNSTILE_STAND_IN_JS = """(() => {
  const token = "XXXX.DUMMY.TOKEN.XXXX";
  const widgets = new Map();
  const solve = (w) => queueMicrotask(() => w.options.callback && w.options.callback(token));
  window.turnstile = {
    render(target, options) {
      const id = "test-" + widgets.size;
      widgets.set(id, { target, options });
      solve(widgets.get(id));
      return id;
    },
    reset(id) { const w = widgets.get(id); if (w) solve(w); },
    remove(id) { widgets.delete(id); },
  };
})();"""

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


def _load_check_spec(check_path: Path) -> CheckSpec:
    """Read and validate /work/check.json before starting Chromium."""
    try:
        raw_bytes = check_path.read_bytes()
    except OSError as exc:
        raise InvalidCheckSpecError(f"could not read check spec: {exc}") from None
    if len(raw_bytes) > MAX_CHECK_BYTES:
        raise InvalidCheckSpecError(f"check spec exceeds {MAX_CHECK_BYTES} bytes")
    try:
        data: object = json.loads(raw_bytes.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise InvalidCheckSpecError(f"invalid check JSON: {exc}") from None
    return parse_check_spec(data)


def _locator(page: Page, name: str) -> Locator:
    return page.locator(name) if name.startswith("#") else page.get_by_test_id(name)


def _run_step(page: Page, step: CheckStep) -> None:
    """Execute one validated CheckStep using Playwright directly."""
    match step.action:
        case StepAction.CLICK:
            _locator(page, step.name).click()
        case StepAction.TYPE:
            # Real key presses, then a look at the box, because a broken box loses what the user types.
            box = _locator(page, step.name)
            box.clear()
            box.press_sequentially(step.value)
            expect(box).not_to_have_value("")
        case StepAction.CHOOSE:
            _locator(page, step.name).select_option(step.value)
        case StepAction.PRESS:
            if step.name:
                _locator(page, step.name).press(step.value)
            else:
                page.keyboard.press(step.value)
        case StepAction.SEE:
            expect(_locator(page, step.name)).to_be_visible(timeout=CHECK_TIMEOUT_MS)
        case StepAction.NOT_SEE:
            expect(_locator(page, step.name)).to_be_hidden(timeout=CHECK_TIMEOUT_MS)
        case StepAction.TEXT:
            expect(_locator(page, step.name)).to_contain_text(step.value, timeout=CHECK_TIMEOUT_MS)
        case StepAction.ADDRESS:
            expect(page).to_have_url(re.compile(re.escape(step.value)), timeout=CHECK_TIMEOUT_MS)
        case StepAction.ATTRIBUTE:
            attribute, _, expected = step.value.partition("=")
            expect(_locator(page, step.name)).to_have_attribute(attribute, expected, timeout=CHECK_TIMEOUT_MS)
        case _:
            assert_never(step.action)


def _classify_exception(exc: Exception) -> int:
    if isinstance(exc, AssertionError):
        msg = str(exc).lower()
        if any(m in msg for m in SCRIPT_ASSERTION_ERROR_MARKERS):
            return EXIT_SCRIPT_ERROR
        return EXIT_ASSERTION_FAILED
    if isinstance(exc, PlaywrightError) and any(m in str(exc).lower() for m in ENV_ERROR_MARKERS):
        return EXIT_ENV_ERROR
    return EXIT_SCRIPT_ERROR


def _is_text_response(content_type: str, resource_type: str | None) -> bool:
    ct = (content_type or "").lower()
    if any(prefix in ct for prefix in BINARY_CONTENT_TYPE_PREFIXES):
        return False
    if any(marker in ct for marker in BINARY_CONTENT_TYPE_SUBSTRINGS):
        return False
    if any(marker in ct for marker in TEXT_CONTENT_TYPE_MARKERS):
        return True
    return not ct and resource_type in ("xhr", "fetch")


def _extract_header(headers: object, name: str) -> str:
    if not isinstance(headers, dict):
        return ""
    target = name.lower()
    for key, value in headers.items():
        if str(key).lower() == target:
            return str(value)
    return ""


def _record_failed_request(request: Request, failed_requests: list[dict[str, object]]) -> None:
    if len(failed_requests) >= MAX_FAILED_REQUESTS:
        return
    # Playwright gives the failure as text. Older versions gave a dict, so nothing is assumed about it.
    try:
        failure: object = request.failure
    except Exception:
        failure = None
    if isinstance(failure, dict):
        failure_val: object = failure.get("errorText") or str(failure)
    elif failure is not None:
        failure_val = str(failure)
    else:
        failure_val = None
    failed_requests.append({
        "url": request.url,
        "method": request.method,
        "resource_type": request.resource_type,
        "failure": failure_val,
    })


def _record_network_response(
    resp: Response,
    network_errors: list[dict[str, object]],
    network_responses: list[dict[str, object]],
) -> None:
    status = resp.status
    method = resp.request.method
    resource_type = resp.request.resource_type
    url = resp.url
    status_text = resp.status_text

    if status >= 400:
        network_errors.append({
            "url": url,
            "status": status,
            "status_text": status_text,
            "method": method,
        })

    if len(network_responses) >= MAX_NETWORK_RESPONSES:
        return
    if resource_type not in ("xhr", "fetch") and status < 400:
        return

    try:
        content_type = _extract_header(resp.headers, "content-type")
    except Exception:
        content_type = ""

    body_snippet: str | None = None
    if _is_text_response(content_type, resource_type):
        try:
            text: object = resp.text()
            if isinstance(text, str):
                body_snippet = text[:MAX_RESPONSE_BODY_SNIPPET]
        except Exception:
            body_snippet = None

    network_responses.append({
        "url": url,
        "method": method,
        "status": status,
        "status_text": status_text,
        "content_type": content_type,
        "body_snippet": body_snippet,
    })


def _capture_failure_screenshot(page: Page, artifacts_dir: Path) -> None:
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


def _capture_page_evidence(
    page: Page,
    artifacts_dir: Path,
    failed_requests: list[dict[str, object]],
    network_responses: list[dict[str, object]],
) -> dict[str, object]:
    """Capture structured page state and network diagnostics into page_evidence.json."""
    page_url: str | None = None
    try:
        url_val: object = page.url
        page_url = str(url_val) if url_val is not None else None
    except Exception:
        page_url = None

    page_title: str | None = None
    try:
        title_val: object = page.title()
        page_title = str(title_val) if title_val is not None else None
    except Exception:
        page_title = None

    aria_snapshot: str | None = None
    try:
        snap: object = page.locator("body").aria_snapshot()
        if isinstance(snap, str):
            aria_snapshot = snap[:MAX_ARIA_SNAPSHOT_CHARS]
    except Exception as snap_exc:
        sys.stderr.write(f"artifact warning (aria_snapshot): {snap_exc}\n")
        aria_snapshot = None

    # What the page scripts return is stored as it comes. Only the reader decides what an entry means.
    interactive_controls: list[object] = []
    try:
        evaluated: object = page.evaluate(INTERACTIVE_CONTROLS_JS, MAX_INTERACTIVE_CONTROLS)
        if isinstance(evaluated, list):
            interactive_controls = evaluated[:MAX_INTERACTIVE_CONTROLS]
    except Exception as eval_exc:
        sys.stderr.write(f"artifact warning (interactive_controls): {eval_exc}\n")

    status_and_alerts: list[object] = []
    try:
        evaluated = page.evaluate(STATUS_AND_ALERTS_JS, MAX_STATUS_ALERTS)
        if isinstance(evaluated, list):
            status_and_alerts = evaluated[:MAX_STATUS_ALERTS]
    except Exception as eval_exc:
        sys.stderr.write(f"artifact warning (status_and_alerts): {eval_exc}\n")

    evidence: dict[str, object] = {
        "page_url": page_url,
        "page_title": page_title,
        "aria_snapshot": aria_snapshot,
        "interactive_controls": interactive_controls,
        "status_and_alerts": status_and_alerts,
        "failed_requests": list(failed_requests[:MAX_FAILED_REQUESTS]),
        "network_responses": list(network_responses[:MAX_NETWORK_RESPONSES]),
    }
    try:
        (artifacts_dir / "page_evidence.json").write_text(
            json.dumps(evidence, indent=2), encoding="utf-8"
        )
    except OSError as write_exc:
        sys.stderr.write(f"artifact warning (page_evidence): {write_exc}\n")
    return evidence


def _write_result_json(
    artifacts_dir: Path,
    exit_code: int,
    failing_step: int | None = None,
    failing_statement: str | None = None,
) -> None:
    payload: dict[str, object] = {
        "exit_code": exit_code,
        "failing_step": failing_step,
        "failing_statement": failing_statement,
    }
    (artifacts_dir / "result.json").write_text(json.dumps(payload), encoding="utf-8")


def _launch_browser(playwright: Playwright) -> Browser:
    """Launch headless Chromium, falling back to system Chrome if bundled binary is absent."""
    args = ["--disable-gpu", "--disable-dev-shm-usage"]
    try:
        return playwright.chromium.launch(headless=True, args=args)
    except PlaywrightError as exc:
        if "executable" not in str(exc).lower():
            raise
        return playwright.chromium.launch(headless=True, channel="chrome", args=args)


def run_container_repro(target_url: str, check_path: Path, artifacts_dir: Path) -> int:
    """Interpret check.json in headless Chromium, write artifacts safely, and return exit code."""
    artifacts_dir.mkdir(parents=True, exist_ok=True)
    console_errors: list[dict[str, object]] = []
    network_errors: list[dict[str, object]] = []
    failed_requests: list[dict[str, object]] = []
    network_responses: list[dict[str, object]] = []
    error_text: str | None = None
    failing_step: int | None = None
    failing_statement: str | None = None
    exit_code = EXIT_ENV_ERROR

    try:
        spec = _load_check_spec(check_path)
    except InvalidCheckSpecError as exc:
        (artifacts_dir / "console.json").write_text("[]", encoding="utf-8")
        (artifacts_dir / "network_errors.json").write_text("[]", encoding="utf-8")
        (artifacts_dir / "error.txt").write_text(f"{type(exc).__name__}: {exc}", encoding="utf-8")
        _write_result_json(artifacts_dir, EXIT_SCRIPT_ERROR, None, None)
        return EXIT_SCRIPT_ERROR

    try:
        with sync_playwright() as playwright:
            try:
                browser = _launch_browser(playwright)
                context = browser.new_context()
                if os.getenv("BF_TURNSTILE_STAND_IN") == "1":
                    context.route(
                        TURNSTILE_SCRIPT_URL,
                        lambda route: route.fulfill(
                            content_type="application/javascript", body=TURNSTILE_STAND_IN_JS
                        ),
                    )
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

            def _on_request_failed(req: Request) -> None:
                _touch_heartbeat(artifacts_dir)
                _record_failed_request(req, failed_requests)

            def _on_response(resp: Response) -> None:
                _touch_heartbeat(artifacts_dir)
                _record_network_response(resp, network_errors, network_responses)

            page.on("console", _on_console)
            page.on("pageerror", lambda exc: console_errors.append({"type": "pageerror", "text": str(exc)}))
            page.on("request", lambda _r: _touch_heartbeat(artifacts_dir))
            page.on("requestfailed", _on_request_failed)
            page.on("response", _on_response)
            page.on("framenavigated", lambda _f: _touch_heartbeat(artifacts_dir))
            page.on("load", lambda _p: _touch_heartbeat(artifacts_dir))
            page.on("domcontentloaded", lambda _p: _touch_heartbeat(artifacts_dir))

            # A function, because mypy takes a name set in the try above as possibly unset inside a
            # `finally` that is itself inside another try.
            def _close_browser() -> None:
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

            current_step: int | None = None
            current_statement: str | None = None
            try:
                _touch_heartbeat(artifacts_dir)
                current_statement = f"open {spec.route}"
                page.emulate_media(reduced_motion="reduce")
                page.set_viewport_size(
                    {"width": 390, "height": 844} if spec.phone_screen else {"width": 1280, "height": 800}
                )
                page.goto(urljoin(target_url, spec.route))
                # Hydration and first requests must finish, or a click on a ready-looking button is lost.
                # Pages that never go quiet are used as they are after the timeout.
                try:
                    page.wait_for_load_state("networkidle", timeout=NETWORKIDLE_TIMEOUT_MS)
                except PlaywrightTimeoutError:
                    pass
                for index, step in enumerate(spec.steps):
                    current_step = index
                    current_statement = step.describe()
                    _touch_heartbeat(artifacts_dir)
                    _run_step(page, step)
                exit_code = EXIT_PASSED
            except Exception as exc:
                exit_code = _classify_exception(exc)
                error_text = f"{type(exc).__name__}: {exc}"
                failing_step = current_step
                failing_statement = current_statement
                if exit_code != EXIT_PASSED:
                    _capture_failure_screenshot(page, artifacts_dir)
                    _capture_page_evidence(page, artifacts_dir, failed_requests, network_responses)
            finally:
                _close_browser()
    except Exception as exc:
        if error_text is None:
            error_text = f"Playwright runtime error: {exc}"
        exit_code = EXIT_ENV_ERROR
    finally:
        (artifacts_dir / "console.json").write_text(json.dumps(console_errors, indent=2), encoding="utf-8")
        (artifacts_dir / "network_errors.json").write_text(json.dumps(network_errors, indent=2), encoding="utf-8")
        if error_text:
            (artifacts_dir / "error.txt").write_text(error_text, encoding="utf-8")
        _write_result_json(artifacts_dir, exit_code, failing_step, failing_statement)

    return exit_code


def main(argv: list[str] | None = None) -> int:
    args = argv if argv is not None else sys.argv[1:]
    if len(args) != 3:
        sys.stderr.write("Usage: python3 -m src.sandbox.container_entry <target_url> <check_path> <artifacts_dir>\n")
        return EXIT_ENV_ERROR
    return run_container_repro(args[0], Path(args[1]), Path(args[2]))


if __name__ == "__main__":
    raise SystemExit(main())
