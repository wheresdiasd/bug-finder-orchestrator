"""Saving one record per run: what the bug finder prints, what the recorder accepts, and what ./bf does around them."""

from __future__ import annotations

import importlib.util
import io
import json
import os
import subprocess
import sys
import threading
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
from pydantic import ValidationError

from src.orchestrator import cli, reproduce, stage1_intent, stage2_repro
from src.orchestrator.cli import Stage1Output, Stage2Output, format_cli_output
from src.orchestrator import finished_run
from src.orchestrator.finished_run import (
    Crashed, FinishedRun, ModelTokens, StepUse, StoppedAfterReading, extract_tokens, finished_run_line, storable,
)
from src.orchestrator.gates import ReadingResult, RunResult
from src.orchestrator.schemas import ReportSummary, RunStatus, StageName
from src.orchestrator.stage2_schemas import Attempt, FailureOpinion, StageFailure, TriageTag
from src.records import save
from src.records.record import FileRef, NoAnswer, Place, RunRecord, outcome_for_db
from src.sandbox import docker_runner
from src.sandbox.results import AttemptOutcome, BrowserRecord, PageEvidence

ROOT = Path(__file__).parent.parent
SKILL = ROOT / ".agents/skills/verify-bug-finder"
RUN_ID = "0123456789ab"
BUG = "I clicked Join the waitlist and nothing happened."
NOT_A_BUG = "Hello, what is the weather today?"
MODELS = {
    "EXTRACT_INTENT_MODEL": "anthropic:claude-haiku-5-5",
    "REPRODUCE_MODEL": "anthropic:claude-sonnet-5-6",
    "CLASSIFY_MODEL": "anthropic:claude-haiku-5-5",
    "INVESTIGATE_MODEL": "google_genai:gemini-3.5-flash-lite",
}


def _load(path: Path) -> ModuleType:
    spec = importlib.util.spec_from_file_location(path.stem, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


scripted_ai = _load(SKILL / "scripts/scripted_ai.py")


def _summary(**changes: Any) -> ReportSummary:
    return ReportSummary(**{"page": "/", "expected_behavior": "opens", "actual_behavior": "nothing", "possible_failure": "x"} | changes)


def _way(outcome: AttemptOutcome = AttemptOutcome.ASSERTION_FAILED, attempt: int = 1, **record: Any) -> Attempt:
    browser = BrowserRecord(outcome=outcome, exit_code=1, attempt=attempt, repro_script_path="r.py", artifacts_dir="a", **record)
    failed = None if outcome == AttemptOutcome.PASSED else 0
    return Attempt(label="page", steps=["click join"], failed_step=failed, script="s", record=browser)


def _judge() -> FailureOpinion:
    return FailureOpinion(problem_match="same_problem", triage_tag=TriageTag.UI_FUNCTIONAL, confidence=0.3, evidence_summary="e")


def _finished(ending: StoppedAfterReading | finished_run.Tested | Crashed, **changes: Any) -> FinishedRun:
    fields: dict[str, Any] = {
        "run_id": RUN_ID, "ended_at": "2026-12-31T00:00:00+00:00", "ending": ending, "attempts": [], "steps": [],
        "tokens": {}, "bug_finder_commit": "abc",
    }
    return FinishedRun(**fields | changes)


def _record(finished: FinishedRun | NoAnswer, files: list[FileRef] | None = None) -> RunRecord:
    place = Place(customer="acme", application="demo", app_commit="0123456789ab")
    return RunRecord(run_id=RUN_ID, place=place, report="r", started_at="2026-12-31T00:00:00Z", finished=finished, files=files or [])


def _save(tmp_path: Path, line: bytes, run_id: str = RUN_ID, exit_code: int = 0) -> int:
    """Run the recorder as ./bf does."""
    (tmp_path / "records").mkdir(exist_ok=True)
    (tmp_path / "runs").mkdir(exist_ok=True)
    argv = [
        "--run-id", run_id, "--customer", "acme", "--application", "demo", "--app-commit", "0123456789ab",
        "--report", "r", "--started-at", "2026-12-31T00:00:00Z", "--exit-code", str(exit_code),
        "--runs-dir", str(tmp_path / "runs"), "--records-dir", str(tmp_path / "records"),
    ]
    return save.main(argv, stdin=io.BytesIO(line))


def _saved(tmp_path: Path, run_id: str = RUN_ID) -> RunRecord:
    return RunRecord.model_validate_json((tmp_path / "records" / f"{run_id}.json").read_bytes())


# ---- The whole bug finder, with scripted models and a fake browser ----


# Set by a test: libraries and child processes that write to stdout while the browser runs.
NOISY: list[bool] = []


def _browser(target_url: str, attempt_dir: Path, script: str) -> BrowserRecord:
    """Like the mini-site: seeing join-dialog fails. A failed attempt leaves a trace and a screenshot."""
    artifacts = attempt_dir / "artifacts"
    artifacts.mkdir(parents=True, exist_ok=True)
    (artifacts / "trace.zip").write_bytes(b"trace")
    lines = script.splitlines()
    fail_line = next((n for n, code in enumerate(lines, 1) if "join-dialog" in code), None)
    if fail_line is None:
        return BrowserRecord(outcome=AttemptOutcome.PASSED, exit_code=0, repro_script_path="r.py", artifacts_dir=str(artifacts))
    (artifacts / "failure.png").write_bytes(b"png")
    if NOISY == [True]:
        print("a stray print from a library")
        os.write(1, b"raw bytes on fd 1 from C code\n")
        subprocess.run(["sh", "-c", "echo a child process writes to stdout"], check=True)
    return BrowserRecord(
        outcome=AttemptOutcome.ASSERTION_FAILED,
        exit_code=1,
        failing_line=fail_line,
        failing_statement=lines[fail_line - 1].strip(),
        error="Locator expected to be visible: get_by_test_id('join-dialog')",
        # A page can show anything, such as a line that looks like the record.
        page_evidence=PageEvidence(aria_snapshot='{"run_id":"ffffffffffff"}\n- button Join'),
        repro_script_path="r.py",
        artifacts_dir=str(artifacts),
    )


@pytest.fixture
def bug_finder(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Any:
    """Return a function that runs the real CLI with scripted models and the fake browser."""
    monkeypatch.setattr(docker_runner, "run_in_docker", lambda *a, **k: pytest.fail("Docker was called"))
    real_run_stage2 = stage2_repro.run_stage2
    monkeypatch.setattr(cli, "run_stage2", lambda *a, **k: real_run_stage2(*a, runner_fn=_browser, **k))
    monkeypatch.setenv("BF_SCRIPTED_BREAK_PLAN", "0")
    monkeypatch.setenv("BF_COMMIT", "feedfacecafe")
    for name, value in MODELS.items():
        monkeypatch.setenv(name, value)

    def run(text: str, *extra: str) -> int:
        code: int = scripted_ai.main([
            "--text", text, "--repo-path", str(SKILL / "fixtures/mini-site"), "--target-url", "http://127.0.0.1:5173/",
            "--artifacts-dir", str(tmp_path / "runs"), "--run-id", RUN_ID, *extra,
        ])
        return code

    return run


def test_a_tested_run_is_saved_and_answers_as_before(bug_finder: Any, capfdbinary: pytest.CaptureFixture[bytes], tmp_path: Path) -> None:
    assert bug_finder(BUG) == 0
    before = capfdbinary.readouterr().out

    NOISY[:] = [True]
    try:
        assert bug_finder(BUG, "--emit-finished-run") == 0
    finally:
        NOISY.clear()
    emitted = capfdbinary.readouterr()
    line = emitted.out
    # Prints, raw writes to fd 1 and child processes all went to stderr.
    assert line.count(b"\n") == 1 and line.endswith(b"\n")
    for noise in (b"stray print", b"raw bytes on fd 1", b"child process writes"):
        assert noise not in line and noise in emitted.err

    assert _save(tmp_path, line) == 0
    after = capfdbinary.readouterr().out
    assert after == before, "the recorder prints the answer byte for byte as the bug finder did"

    record = _saved(tmp_path)
    assert isinstance(record.finished, FinishedRun) and isinstance(record.finished.ending, finished_run.Tested)
    assert [step.step for step in record.finished.steps] == [
        StageName.EXTRACT_INTENT, StageName.REPRODUCE, StageName.CLASSIFY, StageName.INVESTIGATE,
    ]
    assert [step.sequence for step in record.finished.steps] == [1, 2, 3, 4]
    assert record.finished.steps[0].model == "anthropic:claude-haiku-5-5"
    assert set(record.finished.tokens) == set(MODELS.values())
    assert record.finished.tokens["google_genai:gemini-3.5-flash-lite"].cache_write == 0
    assert record.finished.feature_map == (SKILL / "fixtures/mini-site/feature_map.md").read_text(encoding="utf-8")
    assert record.finished.bug_finder_commit == "feedfacecafe"
    assert {"trace.zip", "failure.png"} <= {f.name for f in record.files}
    assert any(a.record.page_evidence is not None for a in record.finished.attempts)
    assert all(f.path == f"{RUN_ID}/attempt_{f.attempt}/artifacts/{f.name}" for f in record.files)
    assert outcome_for_db(record) == (RunStatus.COMPLETE, None, "tested")


def test_a_report_that_is_not_a_bug_stops_after_one_step(bug_finder: Any, capfdbinary: pytest.CaptureFixture[bytes], tmp_path: Path) -> None:
    assert bug_finder(NOT_A_BUG) == 0
    before = capfdbinary.readouterr().out
    assert bug_finder(NOT_A_BUG, "--emit-finished-run") == 0
    assert _save(tmp_path, capfdbinary.readouterr().out) == 0
    assert capfdbinary.readouterr().out == before
    record = _saved(tmp_path)
    assert isinstance(record.finished, FinishedRun) and isinstance(record.finished.ending, StoppedAfterReading)
    assert len(record.finished.steps) == 1 and record.files == [] and record.finished.feature_map is None
    assert outcome_for_db(record) == (RunStatus.NOT_A_BUG, None, "stopped_after_reading")


def test_a_crash_keeps_what_finished_before_it(
    bug_finder: Any, capfdbinary: pytest.CaptureFixture[bytes], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("MADE_UP_API_KEY", "made-up-live-secret-123")

    def _boom(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("provider said no to made-up-live-secret-123 and sk-" + "a1b2" * 6)

    monkeypatch.setattr(reproduce, "make_plan", _boom)
    assert bug_finder(BUG, "--emit-finished-run") == 1
    out = capfdbinary.readouterr()
    assert b"made-up-live-secret" not in out.out + out.err and b"sk-a1b2" not in out.out + out.err
    assert _save(tmp_path, out.out, exit_code=1) == 1
    assert capfdbinary.readouterr().out == b""
    record = _saved(tmp_path)
    assert isinstance(record.finished, FinishedRun)
    ending = record.finished.ending
    assert isinstance(ending, Crashed) and ending.reading is not None
    assert ending.stage == StageName.REPRODUCE and ending.error_type == "RuntimeError"
    assert "[hidden]" in ending.error and len(record.finished.steps) == 2
    assert record.finished.feature_map is not None and record.files == []
    assert outcome_for_db(record) == (RunStatus.FAILED, "reproduce_failed", "crashed")


def test_without_the_new_options_the_command_is_unchanged(bug_finder: Any, capfdbinary: pytest.CaptureFixture[bytes]) -> None:
    assert bug_finder(NOT_A_BUG) == 0
    out = capfdbinary.readouterr().out
    assert json.loads(out)["status"] == "not_a_bug" and out.count(b"\n") > 1


@pytest.mark.parametrize("run_id", ["0123456789AB", "0123456789a", "../etc/passwd", "0123456789abc"])
def test_the_command_takes_only_a_real_run_id(run_id: str) -> None:
    with pytest.raises(SystemExit):
        cli.build_parser().parse_args(["--text", "x", "--run-id", run_id])
    with pytest.raises(SystemExit):
        save.build_parser().parse_args(["--run-id", run_id])


def test_emitting_needs_a_run_id() -> None:
    with pytest.raises(ValueError, match="--run-id"):
        cli.main(["--text", "x", "--emit-finished-run"])


# ---- Steps and tokens ----


def test_a_second_round_numbers_its_steps_after_the_first(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    from src.orchestrator.state import create_initial_state
    from src.orchestrator.schemas import BugReportInput

    rounds: list[str] = []

    def _reproduce(state: Any, **kwargs: Any) -> list[Attempt]:
        from src.orchestrator.prompt_registry import load_prompt
        from src.orchestrator.state import start_step

        start_step(state, StageName.REPRODUCE, load_prompt("plan_page_steps"), "anthropic:claude-sonnet-5-6")
        rounds.append("reproduce")
        way = _way(AttemptOutcome.SCRIPT_ERROR if len(rounds) == 1 else AttemptOutcome.PASSED, attempt=len(rounds))
        state["attempts"].append(way)
        return [way]

    def _classify(state: Any, ways: list[Attempt], *args: Any, **kwargs: Any) -> RunResult:
        from src.orchestrator.prompt_registry import load_prompt
        from src.orchestrator.state import start_step

        start_step(state, StageName.CLASSIFY, load_prompt("classify_bug_diagnosis"), "anthropic:claude-haiku-5-5")
        return RunResult(ways=ways)

    monkeypatch.setattr(stage2_repro, "run_reproduce", _reproduce)
    monkeypatch.setattr(stage2_repro, "run_classify", _classify)
    (tmp_path / "feature_map.md").write_text("# Features\n", encoding="utf-8")
    state = create_initial_state(BugReportInput(text="x"), run_id=RUN_ID)
    state["summary"] = _summary()
    stage2_repro.run_stage2(state, tmp_path, "http://x/", tmp_path / "runs")
    assert [(s.sequence, s.step) for s in state["steps"]] == [
        (1, StageName.REPRODUCE), (2, StageName.CLASSIFY), (3, StageName.REPRODUCE), (4, StageName.CLASSIFY),
    ]
    assert state["feature_map"] == "# Features\n"


def test_stage_1_notes_its_step_even_with_a_model_passed_in(monkeypatch: pytest.MonkeyPatch) -> None:
    from types import SimpleNamespace

    from src.orchestrator.schemas import BugReportInput
    from src.orchestrator.state import create_initial_state

    monkeypatch.setenv("EXTRACT_INTENT_MODEL", "anthropic:claude-haiku-5-5")
    model = SimpleNamespace(with_structured_output=lambda schema: SimpleNamespace(invoke=lambda messages: _summary()))
    state = create_initial_state(BugReportInput(text="x"), run_id=RUN_ID)
    stage1_intent.run_stage1(state, model=model)
    assert [(s.sequence, s.step, s.model) for s in state["steps"]] == [(1, StageName.EXTRACT_INTENT, "anthropic:claude-haiku-5-5")]
    assert len(state["steps"][0].prompt_hash) > 0 and state["current_stage"] == StageName.EXTRACT_INTENT


def _step(model: str, sequence: int = 1) -> StepUse:
    return StepUse(sequence=sequence, step=StageName.EXTRACT_INTENT, model=model, prompt_version="v1", prompt_hash="h")


def test_tokens_are_split_and_named_as_the_steps_name_models() -> None:
    usage: dict[str, dict[str, object]] = {
        "claude-haiku-5-5": {
            "input_tokens": 1000, "output_tokens": 50,
            "input_token_details": {"cache_read": 100, "cache_creation": 0, "ephemeral_5m_input_tokens": 200, "ephemeral_1h_input_tokens": 50},
            "output_token_details": {"reasoning": 30},
        },
        # Gemini sends no cache writes and no output details.
        "gemini-3.5-flash-lite": {"input_tokens": 242326, "output_tokens": 479, "input_token_details": {"cache_read": 184329}},
        "gpt-x": {"input_tokens": 10, "output_tokens": 1},
        "unknown-model": {"input_tokens": 5, "output_tokens": 2, "input_token_details": None},
    }
    steps = [
        _step("anthropic:claude-haiku-5-5"), _step("anthropic:claude-haiku-5-5", 2), _step("google_genai:gemini-3.5-flash-lite", 3),
        _step("openai:gpt-x", 4), _step("openrouter:gpt-x", 5),
    ]
    assert extract_tokens(usage, steps) == {
        "anthropic:claude-haiku-5-5": ModelTokens(input_not_cached=650, input_cached=100, cache_write=250, output=50),
        "google_genai:gemini-3.5-flash-lite": ModelTokens(input_not_cached=57997, input_cached=184329, cache_write=0, output=479),
        # Two step models share this ID, so the provider can't be known.
        "gpt-x": ModelTokens(input_not_cached=10, input_cached=0, cache_write=0, output=1),
        "unknown-model": ModelTokens(input_not_cached=5, input_cached=0, cache_write=0, output=2),
    }


# ---- Text that Postgres can't store, and keys ----


def test_storable_replaces_nul_and_lone_surrogates_everywhere() -> None:
    value = {"k\x00ey": ["a\x00b", "\ud800", "café🔥中文", 3, None, ("\udfff",)]}
    assert storable(value) == {"k\ufffdey": ["a\ufffdb", "\ufffd", "café🔥中文", 3, None, ["\ufffd"]]}
    # The mistake this avoids.
    assert "\ud800".encode("utf-8", errors="replace").decode("utf-8") == "?"


def test_the_line_hides_live_keys_and_holds_no_unstorable_text(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MADE_UP_API_KEY", "made-up-live-secret-123")
    way = _way(error="token made-up-live-secret-123", page_evidence=PageEvidence(aria_snapshot="x\x00\ud800 sk-" + "z9" * 10))
    line = finished_run_line(_finished(StoppedAfterReading(reading=ReadingResult(summary=_summary(page="made-up-live-secret-123"))), attempts=[way]))
    assert b"made-up-live-secret" not in line and b"sk-z9" not in line
    assert line.count(b"\n") == 1 and b"\\u0000" not in line and b"\\ud800" not in line
    assert "\ufffd\ufffd" in line.decode("utf-8")


# ---- What the recorder refuses ----


def _line(**changes: Any) -> bytes:
    return finished_run_line(_finished(StoppedAfterReading(reading=ReadingResult(summary=_summary())), **changes))


GOOD = _line()


@pytest.mark.parametrize(
    ("data", "reason"),
    [
        (b"", "empty_output"),
        (GOOD[:-1], "not_one_line"),
        (b"noise\n" + GOOD, "not_one_line"),
        (GOOD + b"more\n", "not_one_line"),
        (b"prefix " + GOOD, "not_json"),
        (GOOD[:-1] + b" suffix\n", "not_json"),
        (b"\xff\xfe" + GOOD, "not_utf8"),
        (b"[1, 2]\n", "not_an_object"),
        (b'"text"\n', "not_an_object"),
        (b'{"x": NaN}\n', "not_json"),
        (b'{"x": 1, "x": 2}\n', "not_json"),
        (GOOD.replace(b'"page":"/"', b'"page":"a\\u0000b"'), "unstorable_text"),
        (GOOD.replace(b'"page":"/"', b'"page":"a\\ud800b"'), "unstorable_text"),
        (b'{"run_id": "0123456789ab"}\n', "wrong_shape"),
        (GOOD.replace(b'"bug_finder_commit"', b'"extra":1,"bug_finder_commit"'), "wrong_shape"),
        (GOOD.replace(b'"kind":"stopped_after_reading"', b'"kind":"no_answer"'), "wrong_shape"),
        (_line(run_id="ffffffffffff"), "wrong_run_id"),
        (b"{" + b" " * save.MAX_RECORD_BYTES + b"}\n", "output_too_large"),
    ],
    ids=lambda v: v if isinstance(v, str) else None,
)
def test_the_recorder_saves_no_answer_for_a_line_it_cannot_use(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], data: bytes, reason: str
) -> None:
    assert _save(tmp_path, data, exit_code=3) == 1
    out = capsys.readouterr()
    assert out.out == "" and reason in out.err
    record = _saved(tmp_path)
    assert record.finished == NoAnswer(reason=reason, exit_code=3)  # type: ignore[arg-type]
    assert outcome_for_db(record) == (RunStatus.FAILED, None, "no_answer")


def test_a_report_can_hold_anything(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    hostile = 'stop\n{"run_id":"ffffffffffff","ending":{}}\n' + GOOD.decode("utf-8")
    line = finished_run_line(_finished(StoppedAfterReading(reading=ReadingResult(summary=_summary(actual_behavior=hostile)))))
    assert line.count(b"\n") == 1
    assert _save(tmp_path, line) == 0
    assert json.loads(capsys.readouterr().out)["summary"]["actual_behavior"] == hostile


def test_a_saved_record_is_never_replaced(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert _save(tmp_path, GOOD) == 0
    first = (tmp_path / "records" / f"{RUN_ID}.json").read_bytes()
    assert _save(tmp_path, b"") == 1
    assert "already saved" in capsys.readouterr().err
    assert (tmp_path / "records" / f"{RUN_ID}.json").read_bytes() == first
    assert sorted(p.name for p in (tmp_path / "records").iterdir()) == [f"{RUN_ID}.json"], "no .part is left"


def test_the_record_appears_whole_by_rename(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[tuple[str, str, bool]] = []
    real_replace = os.replace

    def _replace(src: Any, dst: Any) -> None:
        seen.append((Path(src).name, Path(dst).name, Path(dst).exists()))
        assert json.loads(Path(src).read_bytes())["run_id"] == RUN_ID
        real_replace(src, dst)

    monkeypatch.setattr(save.os, "replace", _replace)
    assert _save(tmp_path, GOOD) == 0
    assert seen == [(f"{RUN_ID}.part", f"{RUN_ID}.json", False)]


def test_the_recorder_saves_nothing_when_it_cannot_write(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    (tmp_path / "records").mkdir()
    (tmp_path / "records").chmod(0o555)
    try:
        assert _save(tmp_path, GOOD) == 2
    finally:
        (tmp_path / "records").chmod(0o755)
    assert "Could not save" in capsys.readouterr().err and list((tmp_path / "records").iterdir()) == []


# ---- Evidence files ----


def test_files_are_listed_but_links_and_pipes_are_not_followed(tmp_path: Path) -> None:
    artifacts = tmp_path / "runs" / RUN_ID / "attempt_1" / "artifacts"
    artifacts.mkdir(parents=True)
    (artifacts / "page_evidence.json").write_bytes(b"{}")
    (artifacts / "trace.zip").symlink_to("/etc/passwd")
    os.mkfifo(artifacts / "failure.png")
    (tmp_path / "runs" / RUN_ID / "attempt_2").mkdir()
    (tmp_path / "runs" / RUN_ID / "attempt_2" / "artifacts").symlink_to("/etc")
    (tmp_path / "runs" / RUN_ID / "attempt_3").symlink_to(artifacts.parent)

    found: list[FileRef] = []
    worker = threading.Thread(target=lambda: found.extend(save.list_files(tmp_path / "runs", RUN_ID)), daemon=True)
    worker.start()
    worker.join(timeout=5)
    assert not worker.is_alive(), "a pipe made the recorder hang"
    assert found == [
        FileRef(
            attempt=1, name="page_evidence.json", path=f"{RUN_ID}/attempt_1/artifacts/page_evidence.json", size=2,
            sha256="44136fa355b3678a1146ad16f7e8649e94fb4fc21fe77e8310c060f61caaff8a",
        )
    ]
    assert save.list_files(tmp_path / "runs", "ffffffffffff") == []


# ---- The types ----


def test_outcome_for_db_covers_every_ending() -> None:
    reading = ReadingResult(summary=_summary(missing_info=["which button"]))
    tested = finished_run.Tested(reading=reading, result=RunResult(ways=[_way(AttemptOutcome.PASSED)]))
    failed = finished_run.Tested(
        reading=reading,
        result=RunResult(ways=[_way()], opinion=_judge(), stage_error=StageFailure(stage=StageName.INVESTIGATE, error_type="E", error="x")),
    )
    cases: list[tuple[Any, tuple[RunStatus, str | None, str]]] = [
        (StoppedAfterReading(reading=reading), (RunStatus.DETAILS_MISSING, None, "stopped_after_reading")),
        (tested, (RunStatus.NEEDS_A_PERSON, "problem_not_seen", "tested")),
        (failed, (RunStatus.FAILED, "code_search_failed", "tested")),
        (Crashed(stage=StageName.REPRODUCE, error_type="E", error="x"), (RunStatus.FAILED, "reproduce_failed", "crashed")),
        (Crashed(stage=None, error_type="E", error="x"), (RunStatus.FAILED, None, "crashed")),
    ]
    for ending, expected in cases:
        assert outcome_for_db(_record(_finished(ending))) == expected


def test_a_record_refuses_wrong_values() -> None:
    finished = _finished(Crashed(stage=None, error_type="E", error="x"))
    with pytest.raises(ValidationError):
        Place(customer="Acme", application="demo", app_commit="0123456789ab")
    with pytest.raises(ValidationError):
        Place(customer="acme", application="../demo", app_commit="0123456789ab")
    with pytest.raises(ValidationError):
        RunRecord.model_validate({**_record(finished).model_dump(), "started_at": "2026-12-31T00:00:00"})
    with pytest.raises(ValidationError):
        RunRecord.model_validate({**_record(finished).model_dump(), "record_version": 2})
    with pytest.raises(ValidationError):
        FinishedRun.model_validate({**finished.model_dump(), "ending": {"kind": "no_answer", "reason": "empty_output"}})
    with pytest.raises(ValidationError):
        FinishedRun.model_validate({**finished.model_dump(), "run_id": "../x"})
    assert RunRecord.model_validate_json(_record(finished).model_dump_json()) == _record(finished)


def test_a_record_reads_back_as_the_same_result() -> None:
    result = RunResult(ways=[_way()], other_round_ways=[_way(AttemptOutcome.PASSED, 2)], opinion=_judge(), opinion_round=2)
    finished = _finished(finished_run.Tested(reading=ReadingResult(summary=_summary()), result=result))
    back = FinishedRun.model_validate_json(finished_run_line(finished))
    assert back == finished
    assert format_cli_output(Stage2Output(run_id=RUN_ID, stage1=back.ending.reading, stage2=back.ending.result)) == format_cli_output(  # type: ignore[union-attr]
        Stage2Output(run_id=RUN_ID, stage1=ReadingResult(summary=_summary()), stage2=result)
    )
    assert format_cli_output(Stage1Output(stage1=ReadingResult(summary=_summary())))


# ---- ./bf start ----


def _fake_tools(tmp_path: Path, docker: str) -> dict[str, str]:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name, body in {"id": "echo 1000", "stat": "echo 0", "docker": docker}.items():
        (bin_dir / name).write_text(f"#!/bin/sh\n{body}\n", encoding="utf-8")
        (bin_dir / name).chmod(0o755)
    site = tmp_path / "My Site"
    site.mkdir()
    (site / "index.html").write_text("hi\n", encoding="utf-8")
    for args in (["init", "-q", "-b", "main"], ["add", "."], ["-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "x"]):
        subprocess.run(["git", "-C", str(site), *args], check=True, capture_output=True)
    data = tmp_path / "data"
    data.mkdir()
    (data / "current-site.json").write_text('{"application": "old", "app_commit": "0000000", "site_tag": "old"}\n', encoding="utf-8")
    return {"PATH": f"{bin_dir}:{os.environ['PATH']}", "BF_DATA_DIR": str(data), "HOME": str(tmp_path), "BF_SITE_REPO": str(site)}


def test_a_failed_start_leaves_no_website_to_test(tmp_path: Path) -> None:
    env = _fake_tools(tmp_path, 'case "$*" in *"up -d"*) exit 1;; esac')
    done = subprocess.run(["bash", str(ROOT / "bf"), "start", "main"], env=env, capture_output=True, text=True, timeout=30)
    assert done.returncode != 0
    assert not (tmp_path / "data" / "current-site.json").exists()


def test_a_started_website_names_its_application_and_commit(tmp_path: Path) -> None:
    env = _fake_tools(tmp_path, "exit 0")
    done = subprocess.run(["bash", str(ROOT / "bf"), "start", "main"], env=env, capture_output=True, text=True, timeout=30)
    assert done.returncode == 0, done.stderr
    commit = subprocess.run(["git", "-C", env["BF_SITE_REPO"], "rev-parse", "--short=12", "HEAD"], capture_output=True, text=True).stdout.strip()
    started = json.loads((tmp_path / "data" / "current-site.json").read_text(encoding="utf-8"))
    assert started == {"application": "my-site", "app_commit": commit, "site_tag": f"main-{commit}"}


def test_bf_saves_the_record_with_the_recorder(tmp_path: Path) -> None:
    """./bf hands the bug finder's line to the recorder, with the run ID it gave the bug finder."""
    calls = tmp_path / "calls"
    docker = (
        f'echo "$*" >> {calls}\n'
        'case "$*" in *" bug-finder "*) echo \'{"line": 1}\'; echo noise >&2;; '
        f'*" recorder "*) cat > {tmp_path}/recorder-stdin; echo answer;; esac'
    )
    env = _fake_tools(tmp_path, docker)
    data = tmp_path / "data"
    (data / "current-site.json").write_text('{"application": "demo", "app_commit": "0123456789ab", "site_tag": "main-0123456789ab"}\n', encoding="utf-8")
    identity = tmp_path / ".config/bug-finder-identity"
    identity.mkdir(parents=True)
    for name in ("credential-config.json", "certificate-config.json", "certificate.pem", "private-key.pem"):
        (identity / name).write_text("{}", encoding="utf-8")
    customer = tmp_path / ".config/bug-finder-customer"
    customer.mkdir(parents=True)
    (customer / "customer").write_text("acme\n", encoding="utf-8")
    done = subprocess.run(["bash", str(ROOT / "bf"), "run", "the report"], env=env, capture_output=True, text=True, timeout=30)
    assert done.stdout == "answer\n"
    assert (tmp_path / "recorder-stdin").read_text(encoding="utf-8") == '{"line": 1}\n'
    bug_finder, recorder = calls.read_text(encoding="utf-8").splitlines()
    run_id = bug_finder.split("--run-id ")[1].split()[0]
    assert len(run_id) == 12 and "--emit-finished-run" in bug_finder and " -T " in bug_finder
    assert f"--run-id {run_id} --customer acme --application demo --app-commit 0123456789ab" in recorder
    assert f"--records-dir {data}/records" in recorder and (data / "records").is_dir()
    assert done.returncode == 0, done.stderr


if __name__ == "__main__":
    sys.exit(pytest.main([__file__]))
