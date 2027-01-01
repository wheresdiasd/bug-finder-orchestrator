"""End-to-end verification of container_entry.run_container_repro against the buggy demo app."""

from __future__ import annotations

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
from src.sandbox.container_entry import (
    EXIT_ASSERTION_FAILED,
    EXIT_PASSED,
    _launch_browser,
    run_container_repro,
)
from src.orchestrator.failure_sorting import find_setup_block
from src.orchestrator.stage2_prompts import _format_page_evidence
from src.sandbox.docker_runner import run_in_docker
from src.sandbox.results import AttemptOutcome, PageEvidence, SetupProblem
from src.sandbox.script_validator import ValidatedScript

PROMO_REPRO_SCRIPT = """from playwright.sync_api import expect


def repro(page, target_url):
    page.goto(target_url, wait_until="domcontentloaded")
    page.locator("#promo-code").fill("SAVE20")
    with page.expect_response(lambda res: "/api/apply-promo" in res.url):
        page.get_by_role("button", name="Apply Promo").click()
    expect(page.locator("#promo-status")).not_to_be_empty(timeout=2000)
    expect(page.locator("#total")).to_have_text("$80.00", timeout=2000)
"""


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
    """Running a validated SAVE20 repro via run_container_repro fails and writes all artifacts."""
    validated_script = ValidatedScript(PROMO_REPRO_SCRIPT)
    script_path = tmp_path / "repro.py"
    script_path.write_text(str(validated_script), encoding="utf-8")
    artifacts_dir = tmp_path / "artifacts"

    exit_code = run_container_repro(demo_server_url, script_path, artifacts_dir)

    assert exit_code == EXIT_ASSERTION_FAILED == 1

    result_path = artifacts_dir / "result.json"
    assert result_path.exists(), "Missing artifact: result.json"
    result_data = json.loads(result_path.read_text(encoding="utf-8"))
    assert result_data["exit_code"] == EXIT_ASSERTION_FAILED
    assert isinstance(result_data["failing_line"], int) and not isinstance(result_data["failing_line"], bool)
    assert isinstance(result_data["failing_statement"], str) and result_data["failing_statement"].strip()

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


BLOCKED_PAGE = (
    '<div role="alert" hidden>Payment API key is missing</div>'
    '<div role="alert">Verification failed</div>'
    "<button disabled>Pay now</button>"
    '<input aria-invalid="true" aria-label="Card number">'
    '<button aria-disabled="true">Later</button>'
    "<dialog><button disabled>Unseen</button></dialog>"
)
BLOCKED_REPRO_SCRIPT = """def repro(page, target_url):
    page.goto(target_url, wait_until="domcontentloaded")
    page.evaluate("html => document.body.insertAdjacentHTML('beforeend', html)", {page!r})
    with page.expect_response(lambda res: res.url == "{outside}missing"):
        page.evaluate("url => fetch(url, {{mode: 'no-cors'}}).catch(() => 0)", "{outside}missing")
    with page.expect_event("requestfailed"):
        page.evaluate("url => fetch(url).catch(() => 0)", "{closed}gone")
    page.get_by_role("button", name="Pay now").click(timeout=500)
"""


def test_the_reader_takes_everything_the_browser_container_writes(demo_server_url: str, tmp_path: Path) -> None:
    """container_entry.py runs without `src`, so its files and their reader share no code, only names.

    The real writer runs in a real browser, and the real reader then reads its folder. Each check
    compares the two, so a file name, key or shape that changes on one side alone fails here.
    """
    outside = create_server("127.0.0.1", 0)
    threading.Thread(target=outside.serve_forever, daemon=True).start()
    with socket.socket() as unused:
        unused.bind(("127.0.0.1", 0))
        closed_url = f"http://127.0.0.1:{unused.getsockname()[1]}/"
    outside_url = f"http://127.0.0.1:{outside.server_port}/"
    script = ValidatedScript(BLOCKED_REPRO_SCRIPT.format(page=BLOCKED_PAGE, outside=outside_url, closed=closed_url))
    attempt = tmp_path / "attempt_1"
    artifacts = attempt / "artifacts"

    def _container(cmd: list[str], **_: object) -> subprocess.CompletedProcess[str]:
        """Do what the browser container does with this command, in this process."""
        return subprocess.CompletedProcess(cmd, run_container_repro(cmd[-3], attempt / "repro.py", artifacts), "", "")

    try:
        record = run_in_docker(demo_server_url, attempt, script, run_cmd=_container)
    finally:
        outside.shutdown()
        outside.server_close()
    written = {path.name: json.loads(path.read_text(encoding="utf-8")) for path in artifacts.glob("*.json")}

    # result.json, error.txt and the two files the reader only reports the path of.
    assert record.outcome == AttemptOutcome.SCRIPT_ERROR
    assert record.failing_statement == 'page.get_by_role("button", name="Pay now").click(timeout=500)'
    assert written["result.json"] == {
        "exit_code": record.exit_code,
        "failing_line": record.failing_line,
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
    assert find_setup_block(record, demo_server_url) == (
        SetupProblem.APP_TO_THIRD_PARTY,
        f"the page says 'Verification failed' and {refused}",
    )
    evidence.failed_requests.clear()
    assert find_setup_block(record, demo_server_url) == (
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

    def _new_context_with_offline_abort(self: Browser, *args: Any, **kwargs: Any) -> Any:
        # Registered before container_entry creates its page; Playwright checks routes LIFO,
        # so any route container_entry adds for Turnstile would override this abort.
        context = original_new_context(self, *args, **kwargs)
        context.route("https://challenges.cloudflare.com/**", lambda route: route.abort())
        return context

    monkeypatch.setattr(Browser, "new_context", _new_context_with_offline_abort)

    script = ValidatedScript(
        """from playwright.sync_api import expect


def repro(page, target_url):
    page.goto(target_url, wait_until="domcontentloaded")
    status = page.evaluate(
        '''() => new Promise((resolve) => {
            const script = document.createElement("script");
            script.src = "https://challenges.cloudflare.com/turnstile/v0/api.js";
            script.onload = () => resolve({ loaded: true, hasTurnstile: typeof window.turnstile !== "undefined" });
            script.onerror = () => resolve({ loaded: false, hasTurnstile: typeof window.turnstile !== "undefined" });
            document.head.appendChild(script);
        })'''
    )
    page.evaluate(
        "s => { document.body.dataset.turnstileCheck = JSON.stringify(s); }",
        status,
    )
    expect(page.locator("body")).to_have_attribute(
        "data-turnstile-check",
        '{"loaded":false,"hasTurnstile":false}',
    )
"""
    )
    script_path = tmp_path / "repro.py"
    script_path.write_text(str(script), encoding="utf-8")
    artifacts_dir = tmp_path / "artifacts"

    exit_code = run_container_repro(demo_server_url, script_path, artifacts_dir)
    assert exit_code == EXIT_PASSED

