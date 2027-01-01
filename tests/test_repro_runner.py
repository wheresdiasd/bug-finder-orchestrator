"""End-to-end verification of container_entry.run_container_repro against the buggy demo app."""

from __future__ import annotations

import http.server
import json
import socket
import subprocess
import threading
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from playwright.sync_api import Browser, Error as PlaywrightError

from demo_app.server import create_server
from src.orchestrator.failure_sorting import find_setup_block
from src.orchestrator.stage2_prompts import _format_page_evidence
from src.sandbox import container_entry
from src.sandbox.check_spec import CheckSpec, CheckStep, StepAction, dump_check_spec, parse_check_spec
from src.sandbox.container_entry import (
    EXIT_ASSERTION_FAILED,
    EXIT_PASSED,
    _launch_browser,
    run_container_repro,
)
from src.sandbox.docker_runner import run_in_docker
from src.sandbox.results import AttemptOutcome, PageEvidence, SetupProblem

PROMO_CHECK = CheckSpec(
    route="/",
    phone_screen=False,
    steps=(
        CheckStep(action=StepAction.TYPE, name="#promo-code", value="SAVE20"),
        CheckStep(action=StepAction.CLICK, name="#apply-promo"),
        CheckStep(action=StepAction.TEXT, name="#total", value="$80.00"),
    ),
)


@pytest.fixture()
def demo_server_url() -> Iterator[str]:
    """Start the demo checkout server on an ephemeral localhost port and tear it down."""
    server = create_server("127.0.0.1", 0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}/"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def test_container_entry_captures_promo_bug_artifacts(demo_server_url: str, tmp_path: Path) -> None:
    """Running a validated SAVE20 CheckSpec via run_container_repro fails and writes all artifacts."""
    check_path = tmp_path / "check.json"
    check_path.write_text(dump_check_spec(PROMO_CHECK), encoding="utf-8")
    artifacts_dir = tmp_path / "artifacts"

    exit_code = run_container_repro(demo_server_url, check_path, artifacts_dir)

    assert exit_code == EXIT_ASSERTION_FAILED == 1

    result_path = artifacts_dir / "result.json"
    assert result_path.exists(), "Missing artifact: result.json"
    result_data = json.loads(result_path.read_text(encoding="utf-8"))
    assert result_data["exit_code"] == EXIT_ASSERTION_FAILED
    assert result_data["failing_step"] == 2
    assert result_data["failing_statement"] == "text #total '$80.00'"

    page_evidence_path = artifacts_dir / "page_evidence.json"
    assert page_evidence_path.exists(), "Missing artifact: page_evidence.json"
    evidence = PageEvidence.model_validate(json.loads(page_evidence_path.read_text(encoding="utf-8")))
    assert evidence.page_url

    required_non_empty = (
        "console.json",
        "network_errors.json",
        "failure.png",
        "trace.zip",
        "error.txt",
        ".heartbeat",
    )
    for name in required_non_empty:
        artifact = artifacts_dir / name
        assert artifact.exists(), f"Missing artifact: {name}"
        assert artifact.stat().st_size > 0, f"Empty artifact: {name}"

    console_errors = json.loads((artifacts_dir / "console.json").read_text(encoding="utf-8"))
    network_errors = json.loads((artifacts_dir / "network_errors.json").read_text(encoding="utf-8"))

    assert any(
        entry.get("type") == "error" and "500" in entry.get("text", "")
        for entry in console_errors
    ), f"Expected promo 500 console error, got: {console_errors}"

    assert any(
        entry.get("status") == 500 and "/api/apply-promo" in entry.get("url", "")
        for entry in network_errors
    ), f"Expected 500 on /api/apply-promo, got: {network_errors}"


BLOCKED_PAGE_TEMPLATE = """<!DOCTYPE html>
<html lang="en">
<head><meta charset="utf-8"><title>Blocked Checkout</title></head>
<body>
  <div role="alert" hidden>Payment API key is missing</div>
  <div role="alert">Verification failed</div>
  <button id="pay-now" disabled>Pay now</button>
  <input aria-invalid="true" aria-label="Card number">
  <button aria-disabled="true">Later</button>
  <dialog><button disabled>Unseen</button></dialog>
  <div id="ready" hidden>ready</div>
  <script>
    Promise.allSettled([
      fetch("{outside}missing", {{ mode: "no-cors" }}),
      fetch("{closed}gone"),
    ]).then(() => {{
      document.getElementById("ready").hidden = false;
    }});
  </script>
</body>
</html>
"""


def _serve_html(html: str) -> http.server.ThreadingHTTPServer:
    body = html.encode("utf-8")

    class _Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *args: Any) -> None:
            pass

        def do_GET(self) -> None:
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def test_the_reader_takes_everything_the_browser_container_writes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """container_entry.py and docker_runner.py share no artifact-reading code, only names.

    The real writer runs in a real browser, and the real reader then reads its folder. Each check
    compares the two, so a file name, key or shape that changes on one side alone fails here.
    """
    outside = create_server("127.0.0.1", 0)
    threading.Thread(target=outside.serve_forever, daemon=True).start()
    with socket.socket() as unused:
        unused.bind(("127.0.0.1", 0))
        closed_url = f"http://127.0.0.1:{unused.getsockname()[1]}/"
    outside_url = f"http://127.0.0.1:{outside.server_port}/"
    blocked_server = _serve_html(BLOCKED_PAGE_TEMPLATE.format(outside=outside_url, closed=closed_url))
    blocked_url = f"http://127.0.0.1:{blocked_server.server_port}/"

    check = CheckSpec(
        route="/",
        phone_screen=False,
        steps=(
            CheckStep(action=StepAction.SEE, name="#ready"),
            CheckStep(action=StepAction.CLICK, name="#pay-now"),
            CheckStep(action=StepAction.SEE, name="#done"),
        ),
    )
    attempt = tmp_path / "attempt_1"
    artifacts = attempt / "artifacts"
    monkeypatch.setattr("src.sandbox.container_entry.DEFAULT_ACTION_TIMEOUT_MS", 500)

    def _container(cmd: list[str], **_: object) -> subprocess.CompletedProcess[str]:
        """Do what the browser container does with this command, in this process."""
        return subprocess.CompletedProcess(cmd, run_container_repro(cmd[-3], attempt / "check.json", artifacts), "", "")

    try:
        record = run_in_docker(blocked_url, attempt, check, run_cmd=_container)
    finally:
        blocked_server.shutdown()
        blocked_server.server_close()
        outside.shutdown()
        outside.server_close()
    written = {path.name: json.loads(path.read_text(encoding="utf-8")) for path in artifacts.glob("*.json")}

    # result.json, error.txt and the two files the reader only reports the path of.
    assert record.outcome == AttemptOutcome.SCRIPT_ERROR
    assert record.failing_step == 1
    assert record.failing_statement == "click #pay-now"
    assert written["result.json"] == {
        "exit_code": record.exit_code,
        "failing_step": record.failing_step,
        "failing_statement": record.failing_statement,
    }
    assert record.error == (artifacts / "error.txt").read_text(encoding="utf-8").strip()
    assert record.failure_screenshot_path == str(next(artifacts.glob("*.png")))
    assert record.trace_path == str(next(artifacts.glob("*.zip")))

    # The lists and the page evidence: every key and value that was written is in the record.
    assert record.console_errors == written["console.json"] != []
    assert record.network_errors == written["network_errors.json"] != []
    evidence = record.page_evidence
    assert evidence is not None
    assert evidence.model_dump() == written["page_evidence.json"]
    assert all(written["page_evidence.json"].values()), "a part of the evidence stayed empty"
    assert set(written) == {"result.json", "console.json", "network_errors.json", "page_evidence.json"}

    # The keys of every entry. Some of them no code reads by name, but all of them reach the model in the
    # evidence, so a key renamed in the writer alone changes a prompt and must fail here.
    lists = {"console_errors": record.console_errors, "network_errors": record.network_errors} | {
        name: part for name, part in written["page_evidence.json"].items() if isinstance(part, list)
    }
    assert {name: sorted({key for entry in entries for key in entry}) for name, entries in lists.items()} == {
        "console_errors": ["location", "text", "type"],
        "network_errors": ["method", "status", "status_text", "url"],
        "interactive_controls": [
            "aria_describedby_text", "aria_disabled", "aria_invalid", "disabled", "name", "role", "tag", "visible",
        ],
        "status_and_alerts": ["aria_live", "role", "text", "visible"],
        "failed_requests": ["failure", "method", "resource_type", "url"],
        "network_responses": ["body_snippet", "content_type", "method", "status", "status_text", "url"],
    }

    # The keys inside an entry are spelled by the page scripts and by the code that sorts failures and
    # writes the prompt. Each check below needs both spellings to match.
    refused = f"a call to {closed_url}gone (net::ERR_CONNECTION_REFUSED) failed"
    assert find_setup_block(record, blocked_url) == (
        SetupProblem.APP_TO_THIRD_PARTY,
        f"the page says 'Verification failed' and {refused}",
    )
    evidence.failed_requests.clear()
    assert find_setup_block(record, blocked_url) == (
        SetupProblem.APP_TO_THIRD_PARTY,
        f"the page says 'Verification failed' and a call to {outside_url}missing (404) failed",
    )
    shown = _format_page_evidence(evidence).split("disabled_or_invalid_controls:\n")[1].split("\nstatus_and_alerts:\n")
    assert [json.loads(line.removeprefix("  - "))["name"] for line in shown[0].splitlines()] == [
        "Pay now",
        "Card number",
        "Later",
    ]
    assert "Verification failed" in shown[1] and "Payment API key is missing" not in shown[1]


def test_launch_browser_falls_back_to_system_chrome_when_bundled_missing() -> None:
    """_launch_browser uses bundled Chromium first and falls back to channel='chrome' only when missing."""
    calls: list[dict[str, Any]] = []

    def _ok_launch(**kwargs: Any) -> str:
        calls.append(kwargs)
        return "bundled-browser"

    assert _launch_browser(SimpleNamespace(chromium=SimpleNamespace(launch=_ok_launch))) == "bundled-browser"
    assert calls == [{"headless": True, "args": ["--disable-gpu", "--disable-dev-shm-usage"]}]

    calls.clear()

    def _missing_bundled(**kwargs: Any) -> str:
        calls.append(kwargs)
        if "channel" not in kwargs:
            raise PlaywrightError("Executable doesn't exist at /ms-playwright/chrome")
        return "system-chrome"

    assert _launch_browser(SimpleNamespace(chromium=SimpleNamespace(launch=_missing_bundled))) == "system-chrome"
    assert calls == [
        {"headless": True, "args": ["--disable-gpu", "--disable-dev-shm-usage"]},
        {"headless": True, "channel": "chrome", "args": ["--disable-gpu", "--disable-dev-shm-usage"]},
    ]

    calls.clear()

    def _other_error(**kwargs: Any) -> str:
        calls.append(kwargs)
        raise PlaywrightError("Sandbox launch crashed with SIGTRAP")

    with pytest.raises(PlaywrightError, match="SIGTRAP"):
        _launch_browser(SimpleNamespace(chromium=SimpleNamespace(launch=_other_error)))
    assert len(calls) == 1


def test_container_entry_does_not_inject_turnstile_stand_in(
    demo_server_url: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Setting BF_TURNSTILE_STAND_IN=1 does not inject window.turnstile into the browser context."""
    monkeypatch.setenv("BF_TURNSTILE_STAND_IN", "1")
    original_new_context = Browser.new_context
    original_run_step = container_entry._run_step
    turnstile_status: dict[str, Any] = {}

    def _new_context_with_offline_abort(self: Browser, *args: Any, **kwargs: Any) -> Any:
        # Registered before container_entry creates its page; Playwright checks routes LIFO,
        # so any route container_entry adds for Turnstile would override this abort.
        context = original_new_context(self, *args, **kwargs)
        context.route("https://challenges.cloudflare.com/**", lambda route: route.abort())
        return context

    def _run_step_and_probe_turnstile(page: Any, step: Any) -> None:
        original_run_step(page, step)
        if not turnstile_status:
            result = page.evaluate(
                """() => new Promise((resolve) => {
                    const script = document.createElement("script");
                    script.src = "https://challenges.cloudflare.com/turnstile/v0/api.js";
                    script.onload = () => resolve({ loaded: true, hasTurnstile: typeof window.turnstile !== "undefined" });
                    script.onerror = () => resolve({ loaded: false, hasTurnstile: typeof window.turnstile !== "undefined" });
                    document.head.appendChild(script);
                })"""
            )
            turnstile_status.update(result)

    monkeypatch.setattr(Browser, "new_context", _new_context_with_offline_abort)
    monkeypatch.setattr(container_entry, "_run_step", _run_step_and_probe_turnstile)

    spec = parse_check_spec({
        "route": "/",
        "phone_screen": False,
        "steps": [{"action": "see", "name": "#total", "value": ""}],
    })
    check_path = tmp_path / "check.json"
    check_path.write_text(dump_check_spec(spec), encoding="utf-8")
    artifacts_dir = tmp_path / "artifacts"

    exit_code = run_container_repro(demo_server_url, check_path, artifacts_dir)
    assert exit_code == EXIT_PASSED
    assert turnstile_status == {"loaded": False, "hasTurnstile": False}

