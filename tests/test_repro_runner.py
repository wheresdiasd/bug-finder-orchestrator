"""End-to-end verification of container_entry.run_container_repro against the buggy demo app."""

from __future__ import annotations

import json
import threading
from collections.abc import Iterator
from pathlib import Path

import pytest

from demo_app.server import create_server
from src.sandbox.container_entry import EXIT_ASSERTION_FAILED, run_container_repro
from src.sandbox.results import PageEvidence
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
