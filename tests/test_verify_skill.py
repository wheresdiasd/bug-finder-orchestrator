"""Docker-free unit tests for the verify-bug-finder skill (verify.py and scripted_ai.py)."""

from __future__ import annotations

import importlib.util
import json
import os
import signal
import subprocess
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

from src.orchestrator import cli, finished_run, stage2_repro
from src.orchestrator.finished_run import FinishedRun, ModelTokens, StepUse, StoppedAfterReading
from src.orchestrator.gates import ReadingResult, RunResult
from src.orchestrator.schemas import ReportSummary, StageName
from src.records.record import FileRef, Place, RunRecord
from src.sandbox import docker_runner
from src.sandbox.check_spec import CheckSpec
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
    monkeypatch.setattr(verify, "available_memory_kb", lambda: 8 * 1024**2)

    # Free mode succeeds without real credentials or oneup-landing branch.
    assert verify.doctor(site_repo, paid=False, root=tmp_path, env={"BF_IDENTITY_DIR": str(ident)}) == []

    # Low host RAM is flagged regardless of real host memory.
    monkeypatch.setattr(verify, "available_memory_kb", lambda: 1 * 1024**2)
    low_ram_problems = verify.doctor(site_repo, paid=False, root=tmp_path, env={"BF_IDENTITY_DIR": str(ident)})
    assert any("memory is available" in msg for msg in low_ram_problems)
    monkeypatch.setattr(verify, "available_memory_kb", lambda: 8 * 1024**2)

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
    monkeypatch.setattr(verify, "available_memory_kb", lambda: 8 * 1024**2)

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


def _mini_site_fake_browser(target_url: str, attempt_dir: Path, check: CheckSpec) -> BrowserRecord:
    """Simulate fixtures/mini-site/: seeing join-dialog fails, other checks pass."""
    fail_step = next((i for i, step in enumerate(check.steps) if step.name == "join-dialog"), None)
    if fail_step is not None:
        return BrowserRecord(
            outcome=AttemptOutcome.ASSERTION_FAILED,
            exit_code=1,
            failing_step=fail_step,
            failing_statement=check.steps[fail_step].describe(),
            error="Locator expected to be visible: get_by_test_id('join-dialog')",
            page_evidence=PageEvidence(aria_snapshot="- heading Mini Waitlist\n- button Join the waitlist"),
            repro_script_path=str(attempt_dir / "check.json"),
            artifacts_dir=str(attempt_dir / "artifacts"),
        )
    return BrowserRecord(
        outcome=AttemptOutcome.PASSED,
        exit_code=0,
        repro_script_path=str(attempt_dir / "check.json"),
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
    checks = verify.evaluate_bug_answer(
        payload,
        expected_file=verify.MINI_EXPECTED_FILE,
        expected_failed_step=verify.MINI_EXPECTED_FAILED_STEP,
    )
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
    checks = verify.evaluate_bug_answer(
        payload,
        expected_file=verify.MINI_EXPECTED_FILE,
        expected_failed_step=verify.MINI_EXPECTED_FAILED_STEP,
    )
    assert any(not passed for _, passed, _ in checks)


def test_evaluate_bug_answer_rejects_unrelated_failed_step() -> None:
    unrelated_payload = {
        "stage1": {"proceed_to_stage2": True},
        "stage2": {
            "problem_seen": True,
            "stop_reason": None,
            "suspected_files": ["app.js"],
            "tried": ["main join button: FAILED at 'see hero-heading'. Steps that worked before it: none"],
        },
    }
    checks = verify.evaluate_bug_answer(
        unrelated_payload,
        expected_file="app.js",
        expected_failed_step="join-dialog",
    )
    by_label = {label: (passed, detail) for label, passed, detail in checks}
    assert by_label["Stage 2 saw the planted bug (problem_seen: true)"][0] is False
    assert "join-dialog" in str(by_label["Stage 2 saw the planted bug (problem_seen: true)"][1])

    matching_payload = {
        "stage1": {"proceed_to_stage2": True},
        "stage2": {
            "problem_seen": True,
            "stop_reason": None,
            "suspected_files": ["app.js"],
            "tried": ["main join button: FAILED at 'see join-dialog'. Steps that worked before it: click join-btn"],
        },
    }
    matching_checks = verify.evaluate_bug_answer(
        matching_payload,
        expected_file="app.js",
        expected_failed_step="join-dialog",
    )
    assert all(passed for _, passed, _ in matching_checks)


def test_copy_strips_sensitive_env_and_isolates_identity_dir(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    src_repo = tmp_path / "src-repo"
    src_repo.mkdir()
    (src_repo / "README.md").write_text("hello\n", encoding="utf-8")
    site_repo = tmp_path / "site-repo"
    site_repo.mkdir()
    evidence = tmp_path / "evidence"
    evidence.mkdir(parents=True, exist_ok=True)
    real_ident = tmp_path / "real-identity"
    real_ident.mkdir()

    monkeypatch.setattr(verify, "ROOT", src_repo)
    monkeypatch.setattr(
        verify.subprocess,
        "run",
        lambda cmd, **kwargs: subprocess.CompletedProcess(cmd, 0, b"README.md\0", b""),
    )
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-secret")
    monkeypatch.setenv("GOOGLE_API_KEY", "gm-secret")
    monkeypatch.setenv("BF_DATA_DIR", "/tmp/other-data")
    monkeypatch.setenv("BF_SITE_REPO", "/tmp/other-site")
    monkeypatch.setenv("BF_IDENTITY_DIR", str(real_ident))
    monkeypatch.setenv("BF_CUSTOMER_DIR", "/tmp/the-real-customer")
    monkeypatch.setenv("COMPOSE_PROJECT_NAME", "foreign-project")
    monkeypatch.setenv("COMPOSE_FILE", "foreign.yaml")
    monkeypatch.setenv("SAFE_KEEP_VAR", "keep-me")

    free_copy = verify.Copy("free", tmp_path / "base-free", site_repo, evidence, paid=False, copies_count=1)
    assert "ANTHROPIC_API_KEY" not in free_copy.env
    assert "GOOGLE_API_KEY" not in free_copy.env
    assert "BF_DATA_DIR" not in free_copy.env
    assert "COMPOSE_PROJECT_NAME" not in free_copy.env
    assert "COMPOSE_FILE" not in free_copy.env
    assert free_copy.env["SAFE_KEEP_VAR"] == "keep-me"
    assert free_copy.env["BF_SITE_REPO"] == str(site_repo)
    assert free_copy.env["BF_IDENTITY_DIR"] == str(free_copy.identity)
    assert free_copy.env["BF_IDENTITY_DIR"] != str(real_ident)
    assert free_copy.env["BF_COPIES"] == "1"
    assert free_copy.env["BF_CUSTOMER_DIR"] == str(free_copy.customer) != "/tmp/the-real-customer"
    assert (free_copy.customer / "customer").read_text(encoding="utf-8") == "verify-customer\n"

    paid_copy = verify.Copy("paid", tmp_path / "base-paid", site_repo, evidence, paid=True)
    assert "ANTHROPIC_API_KEY" not in paid_copy.env
    assert "COMPOSE_PROJECT_NAME" not in paid_copy.env
    assert paid_copy.env["BF_IDENTITY_DIR"] == str(real_ident)
    assert paid_copy.env["BF_CUSTOMER_DIR"] == str(paid_copy.customer) != "/tmp/the-real-customer"


def _saved_record(kind: str, steps: int, files: int) -> dict[str, Any]:
    return {
        "record_version": 1,
        "run_id": "0123456789ab",
        "place": {"customer": "verify-customer", "application": "mini-site-repo", "app_commit": "0123456789ab"},
        "finished": {
            "ending": {"kind": kind},
            "steps": [{"sequence": n} for n in range(1, steps + 1)],
            "tokens": {"anthropic:claude-haiku-5-5": {}},
        },
        "files": [{"path": f"0123456789ab/attempt_1/artifacts/{n}"} for n in range(files)],
    }


def test_new_record_and_evaluate_record(tmp_path: Path) -> None:
    assert verify.new_record(tmp_path, set()) == (None, "expected one new record in var/records, found []")
    records = tmp_path / "var/records"
    records.mkdir(parents=True)
    (records / "old.json").write_text("{}", encoding="utf-8")
    before = verify.record_names(tmp_path)
    (records / "0123456789ab.json").write_text(json.dumps(_saved_record("tested", 4, 2)), encoding="utf-8")
    record, problem = verify.new_record(tmp_path, before)
    assert problem is None and record is not None
    checks = verify.evaluate_record(record, ending="tested", steps=range(4, 5), has_files=True, run_id="0123456789ab")
    assert all(passed for _, passed, _ in checks), checks

    wrong = verify.evaluate_record(
        _saved_record("tested", 4, 2) | {"finished": {"ending": {"kind": "crashed"}, "steps": [], "tokens": {"claude-haiku-5-5": {}}}},
        ending="stopped_after_reading", steps=range(1, 2), has_files=False, run_id="ffffffffffff",
    )
    failed = {label for label, passed, _ in wrong if not passed}
    assert failed == {
        "record ending is stopped_after_reading", "record has 1-1 steps", "record names each model with its provider",
        "record lists no evidence files", "record run_id matches the answer",
    }


def test_the_website_image_comes_from_current_site_json(tmp_path: Path) -> None:
    (tmp_path / "var").mkdir()
    (tmp_path / "var/current-site.json").write_text(
        '{"application": "demo", "app_commit": "0123456789ab", "site_tag": "main-0123456789ab"}\n', encoding="utf-8"
    )
    assert verify._website_image_tag(tmp_path, "main", tmp_path) == "bug-finder-website:main-0123456789ab"


def test_drive_paid_timeout_runs_bf_stop_in_finally(tmp_path: Path) -> None:
    evidence = tmp_path / "evidence"
    evidence.mkdir(parents=True, exist_ok=True)
    copy_folder = tmp_path / "copy"
    (copy_folder / "var/logs").mkdir(parents=True)
    (copy_folder / "var/logs/run.log").write_text(
        '{"event": "usage", "payload": {"models": {"claude-haiku-5-5": {"input_tokens": 100, "output_tokens": 20}}}}\n',
        encoding="utf-8",
    )

    bf_calls: list[tuple[str, ...]] = []

    class _FakeCopy:
        def __init__(self) -> None:
            self.folder = copy_folder
            self.evidence = evidence

        def bf(self, *args: str, **kwargs: Any) -> None:
            bf_calls.append(args)

        def bf_run(self, report: str, **kwargs: Any) -> subprocess.CompletedProcess[str]:
            raise subprocess.TimeoutExpired(["./bf", "run", report], 600, output=b"partial")

    recorded: list[tuple[str, bool, object]] = []
    details = verify.drive_paid(
        _FakeCopy(),  # type: ignore[arg-type]
        lambda label, passed, detail: recorded.append((label, passed, detail)),
        mode="full",
        branch=verify.PAID_BROKEN_BRANCH,
    )

    assert ("build",) in bf_calls
    assert ("start", verify.PAID_BROKEN_BRANCH) in bf_calls
    assert bf_calls[-1] == ("stop",)
    assert (evidence / "answer.json").read_text(encoding="utf-8") == "partial"
    assert (evidence / "logs/run.log").is_file()
    assert details["cost_usd"] > 0
    assert any(label == "./bf run finished within 600s" and not passed for label, passed, _ in recorded)


def test_copy_cleanup_is_reentrant_and_idempotent(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    copy = verify.Copy.__new__(verify.Copy)
    copy.name = "free"
    copy.folder = tmp_path / "copy"
    copy.folder.mkdir()
    copy.project = "bug-finder-deadbeef"
    copy.tag = "deadbeef"
    copy.env = {"PATH": os.environ.get("PATH", "")}

    docker_calls: list[tuple[str, ...]] = []
    run_calls: list[list[str]] = []
    containers_remaining = ["ctr-1"]

    def _fake_docker(*args: str) -> str:
        docker_calls.append(args)
        if args[:2] == ("ps", "-aq") and "com.docker.compose.project=" in args[-1]:
            return "\n".join(containers_remaining)
        return ""

    def _fake_run(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        run_calls.append(cmd)
        if cmd[:3] == ["docker", "rm", "-f"]:
            containers_remaining.clear()
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(verify, "docker", _fake_docker)
    monkeypatch.setattr(verify.subprocess, "run", _fake_run)

    copy.cleanup()
    copy.cleanup()

    assert run_calls.count(["./bf", "stop"]) == 2
    assert run_calls.count(["docker", "rm", "-f", "ctr-1"]) == 1


def _install_main_harness_mocks(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    left_behind: list[str] | None = None,
    cleanup_hook: Any = None,
) -> dict[str, Any]:
    evidence = tmp_path / "evidence"
    evidence.mkdir(parents=True, exist_ok=True)
    state: dict[str, Any] = {
        "evidence": evidence,
        "cleanup_calls": 0,
        "image_cleanup_args": None,
        "events_finished_project": None,
    }

    class _FakeProc:
        def terminate(self) -> None:
            pass

        def wait(self, timeout: float | None = None) -> int:
            return 0

        def kill(self) -> None:
            pass

    class _FakeCopy:
        def __init__(self, name: str, base: Path, site_repo: Path, ev: Path, **kwargs: Any) -> None:
            self.name = name
            self.folder = base / name
            self.folder.mkdir(parents=True)
            self.evidence = ev
            self.project = "bug-finder-12345678"
            self.tag = "12345678"

        def cleanup(self) -> None:
            state["cleanup_calls"] += 1
            if cleanup_hook is not None:
                cleanup_hook()

        def left_behind(self) -> list[str]:
            return list(left_behind or [])

    monkeypatch.setattr(verify, "doctor", lambda *a, **k: [])
    monkeypatch.setattr(verify, "_new_evidence_dir", lambda root=verify.ROOT: evidence)
    monkeypatch.setattr(verify, "docker", lambda *a: "")
    monkeypatch.setattr(verify, "make_fixture_repo", lambda src, dst: (dst.mkdir(parents=True, exist_ok=True), dst)[1])
    monkeypatch.setattr(verify, "Copy", _FakeCopy)
    monkeypatch.setattr(
        verify,
        "_start_events_capture",
        lambda ev: (_FakeProc(), ev / "docker-events.log"),
    )
    monkeypatch.setattr(
        verify,
        "_finish_events_capture",
        lambda proc, log_path, project: state.__setitem__("events_finished_project", project),
    )
    monkeypatch.setattr(
        verify,
        "_website_image_tag",
        lambda site_repo, branch, copy_folder=None: "bug-finder-website:main-abcdef012345",
    )
    monkeypatch.setattr(
        verify,
        "_cleanup_created_images",
        lambda before, copy, website_image: state.__setitem__("image_cleanup_args", (before, copy.tag, website_image)),
    )
    monkeypatch.setattr(verify, "_git_is_dirty", lambda root=verify.ROOT: False)
    return state


def test_main_sigterm_triggers_cleanup_ignores_second_signal_and_restores_handlers(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    prev_term = signal.getsignal(signal.SIGTERM)
    prev_hup = signal.getsignal(signal.SIGHUP)
    cleanup_finished = False

    def _cleanup_with_second_signal() -> None:
        nonlocal cleanup_finished
        # A second SIGTERM mid-cleanup must not abort cleanup.
        os.kill(os.getpid(), signal.SIGTERM)
        cleanup_finished = True

    state = _install_main_harness_mocks(
        tmp_path,
        monkeypatch,
        cleanup_hook=_cleanup_with_second_signal,
    )

    def _drive_and_sigterm(copy: Any, check: Any, **kwargs: Any) -> dict[str, Any]:
        os.kill(os.getpid(), signal.SIGTERM)
        return {}

    monkeypatch.setattr(verify, "drive_free", _drive_and_sigterm)

    rc = verify.main(["run"])

    assert rc == 128 + signal.SIGTERM
    assert state["cleanup_calls"] == 1
    assert cleanup_finished is True
    assert state["image_cleanup_args"] == (set(), "12345678", "bug-finder-website:main-abcdef012345")
    assert state["events_finished_project"] == "bug-finder-12345678"
    assert signal.getsignal(signal.SIGTERM) == prev_term
    assert signal.getsignal(signal.SIGHUP) == prev_hup

    report = json.loads((state["evidence"] / "report.json").read_text(encoding="utf-8"))
    assert report["dirty"] is False
    assert any(c["check"] == "the run reached its end" and not c["passed"] for c in report["checks"])
    assert any(c["check"] == "nothing is left after the clean-up" and c["passed"] for c in report["checks"])


def test_main_break_plan_exit_codes_for_expected_vs_unexpected_outcomes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    # 1. Expected negative control failure -> exit 1, negative_control_verified: true.
    state_ok = _install_main_harness_mocks(tmp_path / "case1", monkeypatch)

    def _drive_expected_break(copy: Any, check: Any, **kwargs: Any) -> dict[str, Any]:
        check("planted-bug ./bf run exited 0", True)
        check("planted-bug output is valid JSON", True)
        check("Stage 1 proceeded to Stage 2", True)
        check("Stage 2 saw the planted bug (problem_seen: true)", False, "problem_not_seen")
        check("Stage 2 finished with no stop_reason", False, "problem_not_seen")
        check("Stage 2 named app.js in suspected_files", False, [])
        check("planted-bug run logged token usage", True)
        check("non-bug ./bf run exited 0", True)
        check("non-bug output is valid JSON", True)
        check("non-bug run stopped at Stage 1 without stage2", True)
        check("non-bug run set proceed_to_stage2: false", True)
        check("non-bug run set status: not_a_bug", True)
        return {"timings": {}, "usage": None, "cost_usd": 0.0}

    monkeypatch.setattr(verify, "drive_free", _drive_expected_break)
    rc1 = verify.main(["run", "--break-plan"])
    out1 = capsys.readouterr().out
    report1 = json.loads((state_ok["evidence"] / "report.json").read_text(encoding="utf-8"))
    assert rc1 == 1
    assert "NEGATIVE CONTROL VERIFIED" in out1
    assert report1["negative_control_verified"] is True

    # 2. Build/start crash -> exit 2, negative_control_verified: false.
    state_err = _install_main_harness_mocks(tmp_path / "case2", monkeypatch)

    def _drive_build_crash(copy: Any, check: Any, **kwargs: Any) -> dict[str, Any]:
        raise RuntimeError("./bf build failed")

    monkeypatch.setattr(verify, "drive_free", _drive_build_crash)
    rc2 = verify.main(["run", "--break-plan"])
    out2 = capsys.readouterr().out
    report2 = json.loads((state_err["evidence"] / "report.json").read_text(encoding="utf-8"))
    assert rc2 == 2
    assert "UNEXPECTED FAILURE" in out2
    assert report2["negative_control_verified"] is False

    # 3. Leak left after cleanup -> exit 2, negative_control_verified: false.
    state_leak = _install_main_harness_mocks(tmp_path / "case3", monkeypatch, left_behind=["container leaked-1"])
    monkeypatch.setattr(verify, "drive_free", _drive_expected_break)
    rc3 = verify.main(["run", "--break-plan"])
    out3 = capsys.readouterr().out
    report3 = json.loads((state_leak["evidence"] / "report.json").read_text(encoding="utf-8"))
    assert rc3 == 2
    assert "UNEXPECTED FAILURE" in out3
    assert report3["negative_control_verified"] is False

    # 4. Unexpected pass (broken plan somehow passed all checks) -> exit 2.
    state_pass = _install_main_harness_mocks(tmp_path / "case4", monkeypatch)
    monkeypatch.setattr(
        verify,
        "drive_free",
        lambda copy, check, **kwargs: (check("Stage 1 proceeded to Stage 2", True), {})[1],
    )
    rc4 = verify.main(["run", "--break-plan"])
    out4 = capsys.readouterr().out
    report4 = json.loads((state_pass["evidence"] / "report.json").read_text(encoding="utf-8"))
    assert rc4 == 2
    assert "UNEXPECTED PASS" in out4
    assert report4["negative_control_verified"] is False


def _real_run_record(
    *,
    run_id: str,
    report_text: str,
    stages: tuple[StageName, ...],
    tested: bool,
) -> RunRecord:
    models_by_stage = {
        StageName.EXTRACT_INTENT: "anthropic:claude-haiku-5-5",
        StageName.REPRODUCE: "anthropic:claude-sonnet-5-6",
        StageName.CLASSIFY: "anthropic:claude-haiku-5-5",
        StageName.INVESTIGATE: "google_genai:gemini-3.5-flash-lite",
    }
    reading = ReadingResult(
        summary=ReportSummary(
            is_bug_report=tested,
            page="/" if tested else "none",
            expected_behavior="join dialog opens" if tested else "none",
            actual_behavior="nothing happened" if tested else "weather question",
            possible_failure="click join-btn" if tested else "none",
        )
    )
    ending: finished_run.Tested | StoppedAfterReading = (
        finished_run.Tested(reading=reading, result=RunResult()) if tested else StoppedAfterReading(reading=reading)
    )
    steps = [
        StepUse(
            sequence=idx,
            step=stage,
            model=models_by_stage[stage],
            prompt_version="v1",
            prompt_hash="abc123",
        )
        for idx, stage in enumerate(stages, start=1)
    ]
    files = (
        [
            FileRef(
                attempt=1,
                name="trace.zip",
                path=f"{run_id}/attempt_1/artifacts/trace.zip",
                size=5,
                sha256="0" * 64,
            )
        ]
        if tested
        else []
    )
    return RunRecord(
        run_id=run_id,
        place=Place(customer=verify.VERIFY_CUSTOMER, application="mini-site-repo", app_commit="0123456789ab"),
        report=report_text,
        started_at="2026-12-31T00:00:00Z",
        finished=FinishedRun(
            run_id=run_id,
            ended_at="2026-12-31T00:00:05+00:00",
            ending=ending,
            attempts=[],
            steps=steps,
            tokens={
                "anthropic:claude-haiku-5-5": ModelTokens(
                    input_not_cached=100, input_cached=0, cache_write=0, output=20
                )
            },
            bug_finder_commit="0123456789ab",
        ),
        files=files,
    )


def test_drive_free_break_plan_record_steps_and_negative_control(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    three_stages = (StageName.EXTRACT_INTENT, StageName.REPRODUCE, StageName.CLASSIFY)
    four_stages = (StageName.EXTRACT_INTENT, StageName.REPRODUCE, StageName.CLASSIFY, StageName.INVESTIGATE)
    bug_run_id = "0123456789ab"
    non_bug_run_id = "fedcba987654"

    def _run_case(
        case_name: str,
        *,
        argv: list[str],
        bug_stages: tuple[StageName, ...],
        bug_payload: dict[str, Any],
    ) -> tuple[int, str, dict[str, Any]]:
        state = _install_main_harness_mocks(tmp_path / case_name, monkeypatch)

        class _DriveCopy:
            def __init__(self, name: str, base: Path, site_repo: Path, ev: Path, **kwargs: Any) -> None:
                self.name = name
                self.folder = base / name
                self.folder.mkdir(parents=True)
                self.evidence = ev
                self.project = "bug-finder-12345678"
                self.tag = "12345678"
                self.break_plan_override: bool | None = None

            def prepare_throwaway_identity(self) -> None:
                pass

            def write_scripted_override(self, *, break_plan: bool) -> Path:
                self.break_plan_override = break_plan
                return self.folder / "scripted.yaml"

            def bf(self, *args: str, **kwargs: Any) -> None:
                pass

            def bf_run(self, report: str, **kwargs: Any) -> subprocess.CompletedProcess[str]:
                records_dir = self.folder / "var/records"
                logs_dir = self.folder / "var/logs"
                records_dir.mkdir(parents=True, exist_ok=True)
                logs_dir.mkdir(parents=True, exist_ok=True)

                if report == verify.MINI_BUG_REPORT:
                    rec = _real_run_record(
                        run_id=bug_run_id,
                        report_text=report,
                        stages=bug_stages,
                        tested=True,
                    )
                    (records_dir / f"{bug_run_id}.json").write_text(rec.model_dump_json() + "\n", encoding="utf-8")
                    log_path = logs_dir / f"{bug_run_id}.log"
                    log_path.write_text(
                        json.dumps(
                            {
                                "event": "usage",
                                "payload": {
                                    "models": {
                                        "claude-haiku-5-5": {"input_tokens": 100, "output_tokens": 20},
                                    }
                                },
                            }
                        )
                        + "\n",
                        encoding="utf-8",
                    )
                    return subprocess.CompletedProcess(
                        ["./bf", "run", report],
                        0,
                        json.dumps(bug_payload),
                        f"Log: {log_path}\n",
                    )

                rec = _real_run_record(
                    run_id=non_bug_run_id,
                    report_text=report,
                    stages=(StageName.EXTRACT_INTENT,),
                    tested=False,
                )
                (records_dir / f"{non_bug_run_id}.json").write_text(rec.model_dump_json() + "\n", encoding="utf-8")
                non_bug_payload = {
                    "run_id": non_bug_run_id,
                    "proceed_to_stage2": False,
                    "status": "not_a_bug",
                }
                return subprocess.CompletedProcess(["./bf", "run", report], 0, json.dumps(non_bug_payload), "")

            def cleanup(self) -> None:
                state["cleanup_calls"] += 1

            def left_behind(self) -> list[str]:
                return []

        monkeypatch.setattr(verify, "Copy", _DriveCopy)
        rc = verify.main(argv)
        out = capsys.readouterr().out
        report_json = json.loads((state["evidence"] / "report.json").read_text(encoding="utf-8"))
        return rc, out, report_json

    broken_bug_payload = {
        "run_id": bug_run_id,
        "stage1": {"proceed_to_stage2": True},
        "stage2": {
            "problem_seen": False,
            "stop_reason": "problem_not_seen",
            "suspected_files": [],
            "tried": ["check hero: PASSED"],
        },
    }
    passing_bug_payload = {
        "run_id": bug_run_id,
        "stage1": {"proceed_to_stage2": True},
        "stage2": {
            "problem_seen": True,
            "stop_reason": None,
            "suspected_files": [verify.MINI_EXPECTED_FILE],
            "tried": ["main join button: FAILED at 'see join-dialog'. Steps that worked before it: click join-btn"],
        },
    }

    # 1. --break-plan with a real 3-step tested RunRecord -> exit 1, negative_control_verified is True.
    rc1, out1, report1 = _run_case(
        "break-3-steps",
        argv=["run", "--break-plan"],
        bug_stages=three_stages,
        bug_payload=broken_bug_payload,
    )
    assert rc1 == 1
    assert "NEGATIVE CONTROL VERIFIED" in out1
    assert report1["negative_control_verified"] is True
    assert report1["failed"] == 3
    assert report1["records_found"] == 2
    assert any(c["check"] == "planted-bug record has 3-3 steps" and c["passed"] for c in report1["checks"])

    # 2. --break-plan with a 4-step tested RunRecord -> exit 2, UNEXPECTED FAILURE.
    rc2, out2, report2 = _run_case(
        "break-4-steps",
        argv=["run", "--break-plan"],
        bug_stages=four_stages,
        bug_payload=broken_bug_payload,
    )
    assert rc2 == 2
    assert "UNEXPECTED FAILURE" in out2
    assert report2["negative_control_verified"] is False
    assert report2["failed"] == 4
    assert any(
        c["check"] == "planted-bug record has 3-3 steps" and not c["passed"] and c["detail"] == 4
        for c in report2["checks"]
    )

    # 3. Normal break_plan=False with a 4-step tested RunRecord -> exit 0.
    rc3, _, report3 = _run_case(
        "normal-4-steps",
        argv=["run"],
        bug_stages=four_stages,
        bug_payload=passing_bug_payload,
    )
    assert rc3 == 0
    assert report3["failed"] == 0
    assert report3["records_found"] == 2
    assert any(c["check"] == "planted-bug record has 4-4 steps" and c["passed"] for c in report3["checks"])

    # 4. Normal break_plan=False with a 3-step tested RunRecord still fails requiring 4 steps.
    rc4, _, report4 = _run_case(
        "normal-3-steps",
        argv=["run"],
        bug_stages=three_stages,
        bug_payload=passing_bug_payload,
    )
    assert rc4 == 1
    assert report4["failed"] == 1
    failed_checks = [c for c in report4["checks"] if not c["passed"]]
    assert len(failed_checks) == 1
    assert failed_checks[0]["check"] == "planted-bug record has 4-4 steps"
    assert failed_checks[0]["detail"] == 3


def test_events_filter_and_image_cleanup_are_scoped_to_this_copy(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    log_path = tmp_path / "docker-events.log"
    log_path.write_text(
        "\n".join(
            [
                "100\tstart\tbug-finder-aaaa1111-runner-1\tbug-finder-aaaa1111\t",
                "101\tstart\tbf-sandbox-ours\t\tbug-finder-aaaa1111-website",
                "102\tstart\tbf-sandbox-other\t\tbug-finder-bbbb2222-website",
                "103\tstart\tbug-finder-bbbb2222-runner-1\tbug-finder-bbbb2222\t",
            ]
        )
        + "\n",
        encoding="utf-8",
    )

    class _DummyProc:
        def terminate(self) -> None:
            pass

        def wait(self, timeout: float | None = None) -> int:
            return 0

    verify._finish_events_capture(_DummyProc(), log_path, "bug-finder-aaaa1111")  # type: ignore[arg-type]
    filtered = log_path.read_text(encoding="utf-8").splitlines()
    assert filtered == [
        "100 start bug-finder-aaaa1111-runner-1",
        "101 start bf-sandbox-ours",
    ]

    # Exact website image cleanup: never removes another checkout's main-* tag.
    removed: list[list[str]] = []
    copy = verify.Copy.__new__(verify.Copy)
    copy.tag = "aaaa1111"
    monkeypatch.setattr(
        verify,
        "docker",
        lambda *args: "\n".join(
            [
                "bug-finder:aaaa1111",
                "bug-finder-website:main-111111111111",
                "bug-finder-website:main-222222222222",
            ]
        ),
    )
    monkeypatch.setattr(
        verify.subprocess,
        "run",
        lambda cmd, **kwargs: (removed.append(cmd), subprocess.CompletedProcess(cmd, 0, "", ""))[1],
    )
    verify._cleanup_created_images(set(), copy, "bug-finder-website:main-111111111111")
    assert removed == [["docker", "rmi", "bug-finder-website:main-111111111111", "bug-finder:aaaa1111"]]
