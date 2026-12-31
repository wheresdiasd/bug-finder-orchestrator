"""Docker-free unit tests for the verify-bug-finder skill (verify.py and scripted_ai.py)."""

from __future__ import annotations

import importlib.util
import json
import os
import subprocess
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

from src.orchestrator import cli, stage2_repro
from src.sandbox import docker_runner
from src.sandbox.results import AttemptOutcome, BrowserRecord, PageEvidence

ROOT = Path(__file__).parent.parent
VERIFY_SCRIPT = ".agents/skills/verify-bug-finder/scripts/verify.py"
SCRIPTED_AI_SCRIPT = ".agents/skills/verify-bug-finder/scripts/scripted_ai.py"
MINI_SITE_DIR = ROOT / ".agents/skills/verify-bug-finder/fixtures/mini-site"


def _load(rel_path: str) -> ModuleType:
    path = ROOT / rel_path
    spec = importlib.util.spec_from_file_location(path.stem, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


verify = _load(VERIFY_SCRIPT)
scripted_ai = _load(SCRIPTED_AI_SCRIPT)


def test_mini_site_fixture_and_executable_scripts_exist() -> None:
    for rel in verify.FIXTURE_REQUIRED_FILES:
        assert (MINI_SITE_DIR / rel).is_file(), f"missing fixture file: {rel}"

    pkg = json.loads((MINI_SITE_DIR / "package.json").read_text(encoding="utf-8"))
    assert not pkg.get("dependencies")
    assert not pkg.get("devDependencies")

    feature_map = (MINI_SITE_DIR / "feature_map.md").read_text(encoding="utf-8")
    assert "`join-btn`" in feature_map
    assert "`join-dialog`" in feature_map

    app_js = (MINI_SITE_DIR / "app.js").read_text(encoding="utf-8")
    assert scripted_ai.PLANTED_QUOTE in app_js

    assert os.access(ROOT / VERIFY_SCRIPT, os.X_OK)
    assert os.access(ROOT / SCRIPTED_AI_SCRIPT, os.X_OK)


def test_cost_handles_bare_ids_provider_prefixes_and_missing_details() -> None:
    usage = {
        "claude-haiku-5-5": {
            "input_tokens": 1_000_000,
            "output_tokens": 1_000_000,
            "input_token_details": {"cache_read": 200_000, "cache_creation": 100_000},
        },
        "anthropic:claude-sonnet-5-6-20260101": {
            "input_tokens": 500_000,
            "output_tokens": 100_000,
            "input_token_details": {"ephemeral_5m_input_tokens": 100_000},
        },
        "google_genai:gemini-3.5-flash-lite": {
            "input_tokens": 1_000_000,
            "output_tokens": 1_000_000,
        },
        "models/gemini-3.5-flash-lite": {
            "input_tokens": 1_000_000,
            "output_tokens": 0,
            "input_token_details": {"cache_read": None},
        },
    }
    # haiku: (700k * 0.10 + 200k * 0.01 + 100k * 0.125 + 1M * 0.50) / 1M = 0.5845
    # sonnet: (400k * 2.00 + 100k * 2.50 + 100k * 10.00) / 1M = 2.05
    # gemini (google_genai): (1M * 0.30 + 1M * 2.50) / 1M = 2.80
    # gemini (models/): (1M * 0.30) / 1M = 0.30
    expected = 0.5845 + 2.05 + 2.80 + 0.30
    assert verify.cost(usage) == pytest.approx(expected, rel=1e-6)

    with pytest.raises(KeyError, match="unknown-model"):
        verify.cost({"unknown-model": {"input_tokens": 10, "output_tokens": 5}})


def test_find_site_repo_priority(tmp_path: Path) -> None:
    given = tmp_path / "given"
    env_repo = tmp_path / "from-env"
    local_target = tmp_path / "targets/oneup-landing"
    for folder in (given, env_repo, local_target):
        folder.mkdir(parents=True)

    assert verify.find_site_repo(str(given), root=tmp_path, env={"BF_SITE_REPO": str(env_repo)}) == given
    assert verify.find_site_repo(None, root=tmp_path, env={"BF_SITE_REPO": str(env_repo)}) == env_repo
    assert verify.find_site_repo(None, root=tmp_path, env={}) == local_target


def test_doctor_free_and_paid_checks(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    site_repo = tmp_path / "site"
    site_repo.mkdir()
    ident = tmp_path / "identity"
    ident.mkdir()

    def _fake_run(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        if cmd[:2] == ["docker", "info"]:
            return subprocess.CompletedProcess(cmd, 0, "", "")
        if cmd[:2] == ["docker", "ps"]:
            return subprocess.CompletedProcess(cmd, 0, "", "")
        if cmd[0] == "git" and "rev-parse" in cmd:
            return subprocess.CompletedProcess(cmd, 1, "", "missing branch")
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(verify.subprocess, "run", _fake_run)
    monkeypatch.setattr(verify.os, "getuid", lambda: 1000)
    monkeypatch.setattr(verify.shutil, "which", lambda name: f"/usr/bin/{name}")
    monkeypatch.setattr(verify.shutil, "disk_usage", lambda path: type("U", (), {"free": 50 * 1024**3})())

    # Free mode succeeds without real credentials or oneup-landing branch.
    assert verify.doctor(site_repo, paid=False, root=tmp_path, env={"BF_IDENTITY_DIR": str(ident)}) == []

    # Paid mode reports missing website branch and all 4 missing identity files.
    paid_problems = verify.doctor(site_repo, paid=True, root=tmp_path, env={"BF_IDENTITY_DIR": str(ident)})
    assert any(verify.PAID_BROKEN_BRANCH in msg for msg in paid_problems)
    for fname in verify.IDENTITY_FILES:
        assert any(fname in msg for msg in paid_problems)

    # Docker unavailable returns immediately.
    monkeypatch.setattr(
        verify.subprocess,
        "run",
        lambda cmd, **kwargs: subprocess.CompletedProcess(cmd, 1, "", "daemon down"),
    )
    assert verify.doctor(site_repo, paid=False, root=tmp_path) == ["Docker is not available."]


def test_doctor_flags_non_1000_uid_and_legacy_container(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def _fake_run(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        if cmd[:2] == ["docker", "ps"]:
            return subprocess.CompletedProcess(cmd, 0, "abc123\n", "")
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(verify.subprocess, "run", _fake_run)
    monkeypatch.setattr(verify.os, "getuid", lambda: 501)
    monkeypatch.setattr(verify.shutil, "which", lambda name: f"/usr/bin/{name}")
    monkeypatch.setattr(verify.shutil, "disk_usage", lambda path: type("U", (), {"free": 50 * 1024**3})())

    problems = verify.doctor(tmp_path, paid=False, root=tmp_path)
    assert any("ID 1000" in msg for msg in problems)
    assert any("bug-finder" in msg for msg in problems)


def test_timings_records_and_log_helpers(tmp_path: Path) -> None:
    timings = verify.summarize_timings(
        [
            {"iteration": 1.0, "bug_seconds": 11.0, "non_bug_seconds": 1.5, "total_seconds": 12.5},
            {"iteration": 2.0, "bug_seconds": 10.5, "non_bug_seconds": 1.5, "total_seconds": 12.0},
            {"iteration": 3.0, "bug_seconds": 12.0, "non_bug_seconds": 1.5, "total_seconds": 13.5},
        ],
        build_seconds=3.2,
        start_seconds=2.1,
    )
    assert timings["median_seconds"] == 12.5
    assert timings["min_seconds"] == 12.0
    assert timings["max_seconds"] == 13.5
    assert timings["spread_seconds"] == 1.5
    assert timings["observed_limiter"] == "playwright_assertion_timeout_10s"

    assert verify.count_records(tmp_path) == 0
    (tmp_path / "var/records").mkdir(parents=True)
    (tmp_path / "var/records/run-1.json").write_text("{}\n", encoding="utf-8")
    assert verify.count_records(tmp_path) == 1

    log_file = tmp_path / "run.log"
    log_file.write_text(
        'not json\n{"event": "usage", "payload": {"models": {"claude-haiku-5-5": {"input_tokens": 10, "output_tokens": 5}}}}\n',
        encoding="utf-8",
    )
    assert verify.extract_usage_from_log(log_file) == {
        "claude-haiku-5-5": {"input_tokens": 10, "output_tokens": 5}
    }
    assert verify.parse_log_path_from_stderr(f"noise\nLog: {log_file}\n") == log_file


def _mini_site_fake_browser(target_url: str, attempt_dir: Path, script: str) -> BrowserRecord:
    """Simulate fixtures/mini-site/: seeing join-dialog fails, other checks pass."""
    lines = script.splitlines()
    fail_line = next((n for n, code in enumerate(lines, 1) if "'join-dialog'" in code), None)
    if fail_line is not None:
        return BrowserRecord(
            outcome=AttemptOutcome.ASSERTION_FAILED,
            exit_code=1,
            failing_line=fail_line,
            failing_statement=lines[fail_line - 1].strip(),
            error="Locator expected to be visible: get_by_test_id('join-dialog')",
            page_evidence=PageEvidence(aria_snapshot="- heading Mini Waitlist\n- button Join the waitlist"),
            repro_script_path=str(attempt_dir / "repro.py"),
            artifacts_dir=str(attempt_dir / "artifacts"),
        )
    return BrowserRecord(
        outcome=AttemptOutcome.PASSED,
        exit_code=0,
        repro_script_path=str(attempt_dir / "repro.py"),
        artifacts_dir=str(attempt_dir / "artifacts"),
    )


def _run_scripted_cli(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
    *,
    text: str,
    break_plan: bool = False,
) -> tuple[int, dict[str, Any], Path]:
    monkeypatch.setattr(docker_runner, "run_in_docker", lambda *a, **k: pytest.fail("Docker was called"))
    real_run_stage2 = stage2_repro.run_stage2
    monkeypatch.setattr(cli, "run_stage2", lambda *a, **k: real_run_stage2(*a, runner_fn=_mini_site_fake_browser, **k))
    monkeypatch.setenv("BF_SCRIPTED_BREAK_PLAN", "1" if break_plan else "0")

    log_path = tmp_path / f"events-{'break' if break_plan else 'ok'}.jsonl"
    code = scripted_ai.main(
        [
            "--text",
            text,
            "--repo-path",
            str(MINI_SITE_DIR),
            "--target-url",
            "http://127.0.0.1:5173/",
            "--artifacts-dir",
            str(tmp_path / "runs"),
            "--log-file",
            str(log_path),
        ]
    )
    out = capsys.readouterr().out
    return code, json.loads(out), log_path


def test_scripted_ai_catches_planted_bug_and_logs_usage(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    code, payload, log_path = _run_scripted_cli(
        monkeypatch,
        capsys,
        tmp_path,
        text=verify.MINI_BUG_REPORT,
        break_plan=False,
    )
    assert code == 0
    checks = verify.evaluate_bug_answer(payload, expected_file=verify.MINI_EXPECTED_FILE)
    assert all(passed for _, passed, _ in checks), checks

    usage = verify.extract_usage_from_log(log_path)
    assert usage is not None
    assert {"claude-haiku-5-5", "claude-sonnet-5-6", "gemini-3.5-flash-lite"} <= set(usage)
    assert verify.cost(usage) > 0


def test_scripted_ai_stops_non_bug_at_stage1(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    code, payload, log_path = _run_scripted_cli(
        monkeypatch,
        capsys,
        tmp_path,
        text=verify.NON_BUG_REPORT,
        break_plan=False,
    )
    assert code == 0
    checks = verify.evaluate_non_bug_answer(payload)
    assert all(passed for _, passed, _ in checks), checks

    usage = verify.extract_usage_from_log(log_path)
    assert usage is not None
    assert "claude-haiku-5-5" in usage


def test_scripted_ai_break_plan_misses_planted_bug(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    code, payload, _ = _run_scripted_cli(
        monkeypatch,
        capsys,
        tmp_path,
        text=verify.MINI_BUG_REPORT,
        break_plan=True,
    )
    assert code == 0
    assert payload["stage2"]["problem_seen"] is False
    assert payload["stage2"]["stop_reason"] == "problem_not_seen"
    checks = verify.evaluate_bug_answer(payload, expected_file=verify.MINI_EXPECTED_FILE)
    assert any(not passed for _, passed, _ in checks)
