"""End-to-end verification of the Playwright repro runner against the buggy demo app."""

from __future__ import annotations

import json
import threading
from collections.abc import Iterator
from pathlib import Path

import pytest

from demo_app.server import create_server
from src.sandbox.repro_checkout import repro_checkout
from src.sandbox.runner import run_repro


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


def test_repro_runner_captures_promo_bug_artifacts(demo_server_url: str, tmp_path: Path) -> None:
    """Running repro_checkout against the demo app fails and persists all four artifacts."""
    result = run_repro(demo_server_url, tmp_path, repro_checkout)

    assert result["passed"] is False
    assert result["error"]

    artifact_names = ("console.json", "network_errors.json", "failure.png", "trace.zip")
    for name in artifact_names:
        artifact = tmp_path / name
        assert artifact.exists(), f"Missing artifact: {name}"
        assert artifact.stat().st_size > 0, f"Empty artifact: {name}"

    console_errors = json.loads((tmp_path / "console.json").read_text(encoding="utf-8"))
    network_errors = json.loads((tmp_path / "network_errors.json").read_text(encoding="utf-8"))

    assert any(
        entry.get("type") == "error" and "500" in entry.get("text", "")
        for entry in console_errors
    ), f"Expected promo 500 console error, got: {console_errors}"

    assert any(
        entry.get("status") == 500 and "/api/apply-promo" in entry.get("url", "")
        for entry in network_errors
    ), f"Expected 500 on /api/apply-promo, got: {network_errors}"
