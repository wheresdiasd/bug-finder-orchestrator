"""Unit tests for container evidence capture, failing frame extraction, and precondition checks."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from src.sandbox.container_entry import (
    EXIT_BOUNDARY_BLOCKED,
    INTERACTIVE_CONTROLS_JS,
    MAX_ARIA_SNAPSHOT_CHARS,
    MAX_FAILED_REQUESTS,
    MAX_NETWORK_RESPONSES,
    MAX_RESPONSE_BODY_SNIPPET,
    STATUS_AND_ALERTS_JS,
    _capture_page_evidence,
    _extract_failing_frame,
    _record_failed_request,
    _record_network_response,
    run_container_repro,
)
from src.sandbox.script_validator import is_precondition_assertion


class _FakeLocator:
    def __init__(self, snapshot: str | Exception) -> None:
        self._snapshot = snapshot

    def aria_snapshot(self) -> str:
        if isinstance(self._snapshot, Exception):
            raise self._snapshot
        return self._snapshot


class _FakePage:
    def __init__(
        self,
        *,
        url: str = "http://demo:8000/settings",
        title: str = "Settings",
        snapshot: str | Exception = "- main:\n  - button \"Save\" [disabled]",
        controls: list[dict[str, Any]] | Exception | None = None,
        alerts: list[dict[str, Any]] | Exception | None = None,
    ) -> None:
        self.url = url
        self._title = title
        self._snapshot = snapshot
        self._controls = controls if controls is not None else []
        self._alerts = alerts if alerts is not None else []

    def title(self) -> str:
        return self._title

    def locator(self, selector: str) -> _FakeLocator:
        assert selector == "body"
        return _FakeLocator(self._snapshot)

    def evaluate(self, script: str, arg: Any = None) -> Any:
        if "[role=\"alert\"]" in script:
            if isinstance(self._alerts, Exception):
                raise self._alerts
            return self._alerts
        if isinstance(self._controls, Exception):
            raise self._controls
        return self._controls


def test_exit_boundary_blocked_constant() -> None:
    """EXIT_BOUNDARY_BLOCKED is exposed with exit code 4."""
    assert EXIT_BOUNDARY_BLOCKED == 4


def test_evidence_js_checks_visibility_and_sorts_visible_alerts_first() -> None:
    """Both DOM extraction scripts check closed dialogs/hidden ancestors and emit visible."""
    for script in (INTERACTIVE_CONTROLS_JS, STATUS_AND_ALERTS_JS):
        assert "isVisible(el)" in script
        assert "dialog:not([open])" in script
        assert "[hidden]" in script
        assert '[aria-hidden="true"]' in script
        assert "visible:" in script or "\n      visible," in script
    assert "visibleItems" in STATUS_AND_ALERTS_JS
    assert "hiddenItems" in STATUS_AND_ALERTS_JS
    assert "visibleItems.concat(hiddenItems).slice(0, maxItems)" in STATUS_AND_ALERTS_JS


def test_is_precondition_assertion_cases() -> None:
    """AST precondition helper distinguishes pre-action/enabled checks from post-action assertions."""
    pre_click_enabled = (
        "from playwright.sync_api import expect\n"
        "def repro(page, target_url):\n"
        "    page.goto(target_url)\n"
        "    btn = page.get_by_role('button', name='Save')\n"
        "    expect(btn).to_be_enabled()\n"
        "    btn.click()\n"
    )
    assert is_precondition_assertion(pre_click_enabled, 5) is True
    assert is_precondition_assertion(pre_click_enabled, 6) is False

    no_click_enabled = (
        "from playwright.sync_api import expect\n"
        "def repro(page, target_url):\n"
        "    page.goto(target_url)\n"
        "    expect(page.get_by_role('button', name='Save')).to_be_enabled()\n"
    )
    assert is_precondition_assertion(no_click_enabled, 4) is True

    no_click_editable = (
        "from playwright.sync_api import expect\n"
        "def repro(page, target_url):\n"
        "    page.goto(target_url)\n"
        "    expect(page.get_by_label('Email')).to_be_editable()\n"
    )
    assert is_precondition_assertion(no_click_editable, 4) is True

    no_click_attached = (
        "from playwright.sync_api import expect\n"
        "def repro(page, target_url):\n"
        "    page.goto(target_url)\n"
        "    expect(page.locator('#submit')).to_be_attached()\n"
    )
    assert is_precondition_assertion(no_click_attached, 4) is True

    no_click_visible = (
        "from playwright.sync_api import expect\n"
        "def repro(page, target_url):\n"
        "    page.goto(target_url)\n"
        "    expect(page.get_by_role('heading')).to_be_visible()\n"
    )
    assert is_precondition_assertion(no_click_visible, 4) is False

    aria_disabled_before_click = (
        "from playwright.sync_api import expect\n"
        "def repro(page, target_url):\n"
        "    page.goto(target_url)\n"
        "    btn = page.get_by_role('button', name='Save')\n"
        "    expect(btn).to_have_attribute('aria-disabled', 'true')\n"
        "    expect(btn).not_to_have_attribute('aria-disabled', 'true')\n"
        "    expect(btn).to_have_attribute(name='disabled', value='')\n"
        "    btn.click()\n"
    )
    assert is_precondition_assertion(aria_disabled_before_click, 5) is True
    assert is_precondition_assertion(aria_disabled_before_click, 6) is True
    assert is_precondition_assertion(aria_disabled_before_click, 7) is True

    no_click_aria_disabled = (
        "from playwright.sync_api import expect\n"
        "def repro(page, target_url):\n"
        "    page.goto(target_url)\n"
        "    expect(page.locator('#save')).not_to_have_attribute('aria-disabled', 'true')\n"
    )
    assert is_precondition_assertion(no_click_aria_disabled, 4) is True

    pre_click_visible = (
        "from playwright.sync_api import expect\n"
        "def repro(page, target_url):\n"
        "    page.goto(target_url)\n"
        "    expect(page.get_by_role('dialog')).to_be_visible()\n"
        "    page.get_by_role('button', name='Open').click()\n"
    )
    assert is_precondition_assertion(pre_click_visible, 4) is True

    post_click_text = (
        "from playwright.sync_api import expect\n"
        "def repro(page, target_url):\n"
        "    page.goto(target_url)\n"
        "    page.get_by_role('button', name='Save').click()\n"
        "    expect(page.locator('#result')).to_have_text('Saved')\n"
    )
    assert is_precondition_assertion(post_click_text, 5) is False

    post_click_visible = (
        "from playwright.sync_api import expect\n"
        "def repro(page, target_url):\n"
        "    page.goto(target_url)\n"
        "    page.get_by_role('button', name='Open').click()\n"
        "    expect(page.get_by_role('dialog')).to_be_visible()\n"
    )
    assert is_precondition_assertion(post_click_visible, 5) is False

    post_click_enabled = (
        "from playwright.sync_api import expect\n"
        "def repro(page, target_url):\n"
        "    page.goto(target_url)\n"
        "    page.get_by_label('Name').fill('Alice')\n"
        "    expect(page.get_by_role('button', name='Save')).to_be_enabled()\n"
    )
    assert is_precondition_assertion(post_click_enabled, 5) is False

    multiline_pre_click = (
        "from playwright.sync_api import expect\n"
        "def repro(page, target_url):\n"
        "    expect(\n"
        "        page.get_by_role('button', name='Save')\n"
        "    ).to_be_enabled()\n"
        "    page.get_by_role('button', name='Save').click()\n"
    )
    assert is_precondition_assertion(multiline_pre_click, 4) is True

    assert is_precondition_assertion(pre_click_enabled, None) is False
    assert is_precondition_assertion("def broken(:\n", 1) is False


def test_is_precondition_assertion_module_fallback() -> None:
    """When repro() is absent, module-level statements are inspected."""
    code = (
        "expect(page.locator('#save')).to_be_enabled()\n"
        "page.locator('#save').click()\n"
    )
    assert is_precondition_assertion(code, 1) is True
    assert is_precondition_assertion(code, 2) is False


def test_extract_failing_frame_finds_script_line_and_statement(tmp_path: Path) -> None:
    """_extract_failing_frame returns the deepest frame inside repro.py with source text."""
    script_path = tmp_path / "repro.py"
    script_code = (
        "def helper():\n"
        "    raise AssertionError('boom')\n"
        "\n"
        "def repro(page, target_url):\n"
        "    helper()\n"
    )
    script_path.write_text(script_code, encoding="utf-8")

    ns: dict[str, Any] = {}
    exec(compile(script_code, str(script_path), "exec"), ns)

    caught: Exception | None = None
    try:
        ns["repro"](None, "http://demo:8000/")
    except AssertionError as exc:
        caught = exc

    assert caught is not None
    lineno, statement = _extract_failing_frame(caught, script_path)
    assert lineno == 2
    assert statement == "raise AssertionError('boom')"

    other_exc = RuntimeError("outside")
    assert _extract_failing_frame(other_exc, script_path) == (None, None)


def test_capture_page_evidence_writes_valid_json_and_truncates(tmp_path: Path) -> None:
    """_capture_page_evidence writes page_evidence.json with truncated aria_snapshot."""
    long_snapshot = "x" * (MAX_ARIA_SNAPSHOT_CHARS + 1234)
    controls = [
        {
            "tag": "button",
            "role": None,
            "name": "Save",
            "disabled": True,
            "aria_disabled": "true",
            "aria_invalid": None,
            "aria_describedby_text": "Complete required fields",
            "visible": True,
        }
    ]
    alerts = [{"role": "alert", "aria_live": "polite", "text": "Validation required", "visible": True}]
    failed_reqs = [{"url": "https://cdn.example/widget.js", "method": "GET", "resource_type": "script", "failure": "net::ERR_FAILED"}]
    responses = [{"url": "http://demo:8000/api/items", "method": "POST", "status": 500, "status_text": "Internal Server Error", "content_type": "application/json", "body_snippet": '{"error":"db"}'}]

    page = _FakePage(snapshot=long_snapshot, controls=controls, alerts=alerts)
    evidence = _capture_page_evidence(page, tmp_path, failed_reqs, responses)

    out_path = tmp_path / "page_evidence.json"
    assert out_path.is_file()
    persisted = json.loads(out_path.read_text(encoding="utf-8"))
    assert persisted == evidence
    assert persisted["page_url"] == "http://demo:8000/settings"
    assert persisted["page_title"] == "Settings"
    assert len(persisted["aria_snapshot"]) == MAX_ARIA_SNAPSHOT_CHARS
    assert persisted["interactive_controls"] == controls
    assert persisted["status_and_alerts"] == alerts
    assert persisted["failed_requests"] == failed_reqs
    assert persisted["network_responses"] == responses


def test_capture_page_evidence_handles_snapshot_and_evaluate_errors(tmp_path: Path) -> None:
    """aria_snapshot and evaluate failures degrade gracefully without aborting artifact writes."""
    page = _FakePage(
        snapshot=RuntimeError("aria unavailable"),
        controls=RuntimeError("dom detached"),
        alerts=RuntimeError("dom detached"),
    )
    evidence = _capture_page_evidence(page, tmp_path, [], [])

    persisted = json.loads((tmp_path / "page_evidence.json").read_text(encoding="utf-8"))
    assert persisted == evidence
    assert persisted["aria_snapshot"] is None
    assert persisted["interactive_controls"] == []
    assert persisted["status_and_alerts"] == []


def test_record_failed_request_captures_and_caps() -> None:
    """Failed request listener records url/method/resource_type/failure and enforces cap."""
    failed: list[dict[str, Any]] = []
    for idx in range(MAX_FAILED_REQUESTS + 5):
        req = SimpleNamespace(
            url=f"http://demo:8000/asset-{idx}.js",
            method="GET",
            resource_type="script",
            failure="net::ERR_NAME_NOT_RESOLVED" if idx % 2 == 0 else {"errorText": "net::ERR_ABORTED"},
        )
        _record_failed_request(req, failed)

    assert len(failed) == MAX_FAILED_REQUESTS
    assert failed[0] == {
        "url": "http://demo:8000/asset-0.js",
        "method": "GET",
        "resource_type": "script",
        "failure": "net::ERR_NAME_NOT_RESOLVED",
    }
    assert failed[1]["failure"] == "net::ERR_ABORTED"


def test_record_network_response_filters_truncates_and_caps() -> None:
    """Network response listener captures xhr/fetch and 4xx+ with truncated non-binary body snippets."""
    network_errors: list[dict[str, Any]] = []
    network_responses: list[dict[str, Any]] = []

    def _make_resp(
        url: str,
        status: int,
        resource_type: str,
        content_type: str,
        body: str,
        method: str = "POST",
    ) -> Any:
        return SimpleNamespace(
            url=url,
            status=status,
            status_text="OK" if status < 400 else "Error",
            headers={"Content-Type": content_type},
            request=SimpleNamespace(method=method, resource_type=resource_type),
            text=lambda: body,
        )

    # Normal document/image responses are ignored.
    _record_network_response(
        _make_resp("http://demo:8000/", 200, "document", "text/html", "<html></html>", "GET"),
        network_errors,
        network_responses,
    )
    _record_network_response(
        _make_resp("http://demo:8000/logo.png", 200, "image", "image/png", "PNG", "GET"),
        network_errors,
        network_responses,
    )
    assert network_responses == []
    assert network_errors == []

    # Long JSON fetch response is recorded and truncated to 500 chars.
    long_json = '{"detail":"' + ("a" * (MAX_RESPONSE_BODY_SNIPPET + 200)) + '"}'
    _record_network_response(
        _make_resp("http://demo:8000/api/items", 200, "fetch", "application/json; charset=utf-8", long_json),
        network_errors,
        network_responses,
    )
    assert len(network_responses) == 1
    assert len(network_responses[0]["body_snippet"]) == MAX_RESPONSE_BODY_SNIPPET
    assert network_errors == []

    # Binary 404 records metadata in both lists without a body snippet.
    _record_network_response(
        _make_resp("http://demo:8000/missing.png", 404, "image", "image/png", "BINARY", "GET"),
        network_errors,
        network_responses,
    )
    assert len(network_errors) == 1
    assert network_errors[0]["status"] == 404
    assert len(network_responses) == 2
    assert network_responses[1]["body_snippet"] is None

    # Cap enforcement at MAX_NETWORK_RESPONSES.
    for idx in range(MAX_NETWORK_RESPONSES + 5):
        _record_network_response(
            _make_resp(f"http://demo:8000/api/{idx}", 200, "xhr", "application/json", "{}"),
            network_errors,
            network_responses,
        )
    assert len(network_responses) == MAX_NETWORK_RESPONSES


def test_record_network_response_handles_body_read_error() -> None:
    """If resp.text() raises, body_snippet falls back to None while metadata is kept."""
    def _boom() -> str:
        raise RuntimeError("body unavailable")

    resp = SimpleNamespace(
        url="http://demo:8000/api/fail",
        status=502,
        status_text="Bad Gateway",
        headers={"content-type": "application/json"},
        request=SimpleNamespace(method="POST", resource_type="fetch"),
        text=_boom,
    )
    network_errors: list[dict[str, Any]] = []
    network_responses: list[dict[str, Any]] = []
    _record_network_response(resp, network_errors, network_responses)
    assert len(network_errors) == 1
    assert len(network_responses) == 1
    assert network_responses[0]["body_snippet"] is None
    assert network_responses[0]["content_type"] == "application/json"


def test_run_container_repro_captures_evidence_on_env_error(
    tmp_path: Path, monkeypatch: Any
) -> None:
    """On EXIT_ENV_ERROR while page is alive, failure.png, page_evidence.json, and failing frame are captured."""
    script_path = tmp_path / "repro.py"
    script_path.write_text(
        "from playwright.sync_api import Error as PlaywrightError\n"
        "def repro(page, target_url):\n"
        "    raise PlaywrightError('net::ERR_CONNECTION_REFUSED')\n",
        encoding="utf-8",
    )
    artifacts = tmp_path / "artifacts"
    screenshot_called = {"value": False}

    class _FakeTracing:
        def start(self, **kwargs: Any) -> None:
            pass

        def stop(self, **kwargs: Any) -> None:
            Path(kwargs["path"]).write_bytes(b"PK\x03\x04")

    class _FakeCtxPage(_FakePage):
        def set_default_navigation_timeout(self, ms: int) -> None:
            pass

        def set_default_timeout(self, ms: int) -> None:
            pass

        def on(self, event: str, handler: Any) -> None:
            pass

        def screenshot(self, **kwargs: Any) -> None:
            screenshot_called["value"] = True
            Path(kwargs["path"]).write_bytes(b"\x89PNG\r\n\x1a\n")

    class _FakeContext:
        tracing = _FakeTracing()

        def new_page(self) -> _FakeCtxPage:
            return _FakeCtxPage()

        def close(self) -> None:
            pass

    class _FakeBrowser:
        def new_context(self) -> _FakeContext:
            return _FakeContext()

        def close(self) -> None:
            pass

    class _FakePWManager:
        chromium = SimpleNamespace(launch=lambda **kwargs: _FakeBrowser())

        def __enter__(self) -> _FakePWManager:
            return self

        def __exit__(self, *args: Any) -> None:
            pass

    monkeypatch.setattr("src.sandbox.container_entry.sync_playwright", lambda: _FakePWManager())

    code = run_container_repro("http://demo:8000/", script_path, artifacts)
    assert code == 3
    assert screenshot_called["value"] is True
    assert (artifacts / "failure.png").is_file()
    assert (artifacts / "page_evidence.json").is_file()
    result = json.loads((artifacts / "result.json").read_text(encoding="utf-8"))
    assert result["exit_code"] == 3
    assert result["failing_line"] == 3
    assert result["failing_statement"] == "raise PlaywrightError('net::ERR_CONNECTION_REFUSED')"


def test_run_container_repro_writes_failing_frame_fields_on_syntax_error(tmp_path: Path) -> None:
    """result.json keeps exit_code and includes failing_line/failing_statement keys."""
    bad_script = tmp_path / "repro.py"
    bad_script.write_text("def broken(:\n", encoding="utf-8")
    artifacts = tmp_path / "artifacts"

    code = run_container_repro("http://demo:8000/", bad_script, artifacts)
    assert code == 2
    result = json.loads((artifacts / "result.json").read_text(encoding="utf-8"))
    assert result["exit_code"] == 2
    assert "failing_line" in result
    assert "failing_statement" in result
