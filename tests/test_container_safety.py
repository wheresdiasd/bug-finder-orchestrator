"""Safety tests for reading untrusted results and for the runner's strict request rules."""

from __future__ import annotations

import json
import os
import queue
import shutil
import socket
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from src.sandbox import container_entry, docker_runner, runner_client, runner_service, safe_results
from src.sandbox.check_spec import (
    MAX_STEPS,
    MAX_VALUE_CHARS,
    CheckSpec,
    CheckStep,
    InvalidCheckSpecError,
    StepAction,
    check_spec_to_dict,
)
from src.sandbox.docker_runner import run_in_docker
from src.sandbox.launch import ContainerResult, _run_with_heartbeat
from src.sandbox.results import AttemptOutcome


@pytest.fixture(autouse=True)
def _no_real_docker(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(runner_service, "reset_website", lambda name: None)


REAL_RESET = runner_service.reset_website
CHECK = CheckSpec(route="/", phone_screen=False, steps=(CheckStep(action=StepAction.SEE, name="#total"),))
CHECK_DICT = check_spec_to_dict(CHECK)
SETTINGS = {
    "BF_TARGET_URL": "http://127.0.0.1:5173/",
    "BF_SANDBOX_IMAGE": "sandbox:test",
    "BF_WEBSITE": "site",
}


def _free(count: int = 1) -> queue.SimpleQueue[str]:
    return runner_service.free_copies("site", count)


def _request(**changes: Any) -> bytes:
    return json.dumps({"action": "run", "run_id": "0123456789ab", "attempt": 1, "check": CHECK_DICT, **changes}).encode()


@pytest.mark.parametrize("name", ["error.txt", "console.json", "page_evidence.json", "failure.png", "trace.zip"])
def test_linked_result_files_are_ignored(tmp_path: Path, name: str) -> None:
    secret = tmp_path / "secret.env"
    secret.write_text('["FAKE-KEY"]', encoding="utf-8")
    attempt = tmp_path / "attempt_1"

    def _attack(cmd: list[str], **_: Any) -> Any:
        (attempt / "artifacts" / name).symlink_to(secret)
        return SimpleNamespace(returncode=2, stdout="", stderr="plain error")

    record = run_in_docker("http://demo/", attempt, CHECK, run_cmd=_attack)
    assert "FAKE-KEY" not in record.model_dump_json()
    assert record.failure_screenshot_path is None and record.trace_path is None


def test_linked_artifacts_folder_is_ignored(tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "error.txt").write_text("FAKE-KEY", encoding="utf-8")
    attempt = tmp_path / "attempt_1"

    def _attack(cmd: list[str], **_: Any) -> Any:
        (attempt / "artifacts").rmdir()
        (attempt / "artifacts").symlink_to(outside)
        return SimpleNamespace(returncode=2, stdout="", stderr="plain error")

    assert run_in_docker("http://demo/", attempt, CHECK, run_cmd=_attack).error == "plain error"


def test_pipes_and_oversized_files_are_safe(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    artifacts = tmp_path / "artifacts"
    artifacts.mkdir()
    os.mkfifo(artifacts / "error.txt")
    assert safe_results.read_result_text(artifacts, "error.txt") is None
    monkeypatch.setattr(safe_results, "MAX_TEXT_BYTES", 10)
    (artifacts / "big.json").write_text("x" * 50, encoding="utf-8")
    assert safe_results.read_result_text(artifacts, "big.json") is None
    assert safe_results.read_result_text(artifacts, "big.json", truncate=True) == "x" * 10


@pytest.mark.parametrize(
    "raw",
    [
        b"not json",
        b"[]",
        _request(image="evil"),
        _request(network="host"),
        _request(target_url="http://example.com"),
        _request(attempt_dir="/etc"),
        _request(turnstile_stand_in=True),
        _request(action="exec"),
        _request(action="save"),
        _request(run_id="../../etc"),
        _request(run_id="0123456789ab\n"),
        _request(attempt=0),
        _request(attempt=True),
        _request(attempt=11),
        _request(attempt="1"),
        _request(check=["x"]),
        _request(check="def repro(page, target_url): pass"),
        _request(check={"route": "/", "phone_screen": False, "steps": [{"action": "text", "name": "#x", "value": "\ud800"}]}),
        _request(
            check={
                "route": "/",
                "phone_screen": False,
                "steps": [{"action": "type", "name": "#x", "value": "a" * MAX_VALUE_CHARS}] * 20
                + [{"action": "see", "name": "#x", "value": ""}],
            }
        ),
        json.dumps({"action": "run", "run_id": "0123456789ab", "attempt": 1, "script": "def repro(p, u): pass"}).encode(),
        b"x" * (runner_service.MAX_REQUEST_BYTES + 1),
    ],
)
def test_runner_refuses_anything_unexpected(raw: bytes) -> None:
    with pytest.raises(runner_service.Refused):
        runner_service.parse_request(raw)


@pytest.mark.parametrize(
    ("label", "payload"),
    [
        (
            "getattr_builtins",
            "getattr(__builtins__, '__import__')('os').system('id')",
        ),
        (
            "subclasses_gadget",
            {
                "route": "/",
                "phone_screen": False,
                "steps": [{"action": "().__class__.__bases__[0].__subclasses__()", "name": "#x", "value": ""}],
            },
        ),
        (
            "urllib_urlopen",
            {
                "route": "https://attacker.example/exfil",
                "phone_screen": False,
                "steps": [{"action": "see", "name": "urllib.request.urlopen", "value": ""}],
            },
        ),
        (
            "page_evaluate",
            {
                "route": "/",
                "phone_screen": False,
                "steps": [{"action": "evaluate", "name": "", "value": "() => fetch('http://127.0.0.1:5173/')"}],
            },
        ),
        (
            "infinite_loop_payload",
            {
                "route": "/",
                "phone_screen": False,
                "steps": [{"action": "for _ in iter(int, 1): pass", "name": "#x", "value": ""}],
            },
        ),
        (
            "step_cap_51",
            {
                "route": "/",
                "phone_screen": False,
                "steps": [{"action": "see", "name": "#total", "value": ""}] * (MAX_STEPS + 1),
            },
        ),
    ],
)
def test_both_seams_reject_all_legacy_validator_bypass_classes(
    tmp_path: Path, label: str, payload: Any
) -> None:
    """Every bypass class documented against the old AST denylist is rejected at both runner and sandbox seams."""
    raw_request = _request(check=payload)
    with pytest.raises(runner_service.Refused):
        runner_service.parse_request(raw_request)

    check_file = tmp_path / f"{label}.json"
    check_file.write_text(json.dumps(payload), encoding="utf-8")
    with pytest.raises(InvalidCheckSpecError):
        container_entry._load_check_spec(check_file)


def test_runner_uses_only_its_own_settings(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[list[str]] = []

    def _fake(cmd: list[str], *_: Any) -> ContainerResult:
        seen.append(cmd)
        return ContainerResult(0, "", "", None)

    monkeypatch.setattr(runner_service, "_run_with_heartbeat", _fake)
    settings = {**SETTINGS, "BF_RUNS_DIR": str(tmp_path)}
    assert runner_service.handle_request(_request(), settings, _free())["exit_code"] == 0
    cmd = seen[0]
    assert "sandbox:test" in cmd
    assert cmd[-5:] == ["-m", "src.sandbox.container_entry", "http://127.0.0.1:5173/", "/work/check.json", "/work/artifacts"]
    assert cmd[cmd.index("--network") + 1] == "container:site-1"
    assert cmd[cmd.index("-v") + 1] == f"{tmp_path}/0123456789ab/attempt_1:/work:rw"
    assert (tmp_path / "0123456789ab" / "attempt_1" / "check.json").is_file()
    assert not any("BF_TURNSTILE_STAND_IN" in arg for arg in cmd)
    with pytest.raises(runner_service.Refused, match="already exists"):
        runner_service.handle_request(_request(), settings, _free())


def test_cleanup_leaves_the_tests_of_other_copies_alone(monkeypatch: pytest.MonkeyPatch) -> None:
    tests = {"ours": "oneup.bug-finder=site", "theirs": "oneup.bug-finder=other-site"}

    def _docker(cmd: list[str], **_: Any) -> Any:
        if cmd[1] == "ps":
            wanted = cmd[cmd.index("--filter") + 1].removeprefix("label=")
            return SimpleNamespace(stdout="\n".join(name for name, label in tests.items() if label == wanted))
        assert cmd[:3] == ["docker", "rm", "-f"]
        for name in cmd[3:]:
            del tests[name]
        return SimpleNamespace(stdout="")

    monkeypatch.setattr(runner_service.subprocess, "run", _docker)
    runner_service.remove_leftovers("site")
    assert list(tests) == ["theirs"]


def test_a_browser_test_is_marked_as_ours_and_stops_itself_after_the_runner_would(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def _fake(cmd: list[str], artifacts: Path, name: str, idle: float, runner_limit: float, *_: Any) -> ContainerResult:
        assert cmd[cmd.index("--label") + 1] == "oneup.bug-finder=site"
        assert cmd[cmd.index("--entrypoint") + 1] == "timeout"
        assert int(cmd[cmd.index("KILL") + 1]) > runner_limit
        return ContainerResult(0, "", "", None)

    monkeypatch.setattr(runner_service, "_run_with_heartbeat", _fake)
    settings = {**SETTINGS, "BF_RUNS_DIR": str(tmp_path)}
    assert runner_service.handle_request(_request(), settings, _free())["exit_code"] == 0


def test_bug_finder_goes_through_the_runner(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def _fake(cmd: list[str], artifacts: Path, *_: Any) -> ContainerResult:
        (artifacts / "result.json").write_text('{"exit_code": 1, "failing_step": 0}', encoding="utf-8")
        (artifacts / "error.txt").write_text("AssertionError: broken", encoding="utf-8")
        return ContainerResult(1, "", "", None)

    monkeypatch.setattr(runner_service, "_run_with_heartbeat", _fake)
    monkeypatch.setattr(docker_runner, "_run_with_heartbeat", lambda *a, **k: pytest.fail("used Docker directly"))
    sock = tmp_path / "r.sock"
    runs = tmp_path / "runs"
    runs.mkdir()
    server = runner_service.RunnerServer(str(sock), {**SETTINGS, "BF_RUNS_DIR": str(runs)}, _free())
    threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()
    monkeypatch.setenv(runner_client.SOCKET_ENV, str(sock))
    monkeypatch.setenv("BF_TARGET_URL", "http://127.0.0.1:5173/")
    run = runs / "0123456789ab"
    try:
        record = run_in_docker("http://127.0.0.1:5173/", run / "attempt_1", CHECK)
        assert (record.outcome, record.failing_step) == (AttemptOutcome.ASSERTION_FAILED, 0)
        assert run_in_docker("http://127.0.0.1:5173/", run / "attempt_1", CHECK).outcome == AttemptOutcome.ENV_ERROR
        with pytest.raises(ValueError, match="only tests"):
            run_in_docker("http://example.com/", run / "attempt_3", CHECK)
    finally:
        server.shutdown()
        server.server_close()
    assert run_in_docker("http://127.0.0.1:5173/", run / "attempt_4", CHECK).outcome == AttemptOutcome.ENV_ERROR


def test_tests_run_together_but_never_share_a_website_copy(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    both_running = threading.Barrier(2, timeout=5)
    busy: list[str] = []
    seen: list[str] = []

    def _fake(cmd: list[str], *_: Any) -> ContainerResult:
        site = cmd[cmd.index("--network") + 1]
        assert site not in busy
        busy.append(site)
        seen.append(site)
        both_running.wait()
        busy.remove(site)
        return ContainerResult(0, "", "", None)

    monkeypatch.setattr(runner_service, "_run_with_heartbeat", _fake)
    settings, free = {**SETTINGS, "BF_RUNS_DIR": str(tmp_path)}, _free(2)
    with ThreadPoolExecutor(4) as pool:
        replies = list(pool.map(lambda n: runner_service.handle_request(_request(attempt=n), settings, free), range(1, 5)))
    assert [reply["exit_code"] for reply in replies] == [0] * 4
    assert set(seen) == {"container:site-1", "container:site-2"}


def test_a_website_copy_is_given_back_after_a_problem(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def _broken(name: str) -> None:
        raise runner_service.Refused("website did not start")

    monkeypatch.setattr(runner_service, "reset_website", _broken)
    free = _free()
    with pytest.raises(runner_service.Refused, match="did not start"):
        runner_service.handle_request(_request(), {**SETTINGS, "BF_RUNS_DIR": str(tmp_path)}, free)
    assert free.get_nowait() == "site-1"


@pytest.mark.parametrize("problem", [subprocess.CalledProcessError(1, "docker"), subprocess.TimeoutExpired("docker", 30)])
def test_a_missing_or_stuck_website_copy_is_named(monkeypatch: pytest.MonkeyPatch, problem: Exception) -> None:
    def _docker(*_: Any, timeout: float, **__: Any) -> None:
        raise problem

    monkeypatch.setattr(runner_service.subprocess, "run", _docker)
    with pytest.raises(runner_service.Refused, match="website copy site-2 did not restart"):
        REAL_RESET("site-2")


def test_oversized_output_is_stopped_and_deleted(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(runner_service, "MAX_ATTEMPT_BYTES", 300)

    def _fake(cmd: list[str], artifacts: Path, *rest: Any) -> ContainerResult:
        assert rest[-1]() is None
        (artifacts / "big").write_bytes(b"x" * 500)
        assert "too much" in rest[-1]()
        return ContainerResult(0, "", "", None)

    monkeypatch.setattr(runner_service, "_run_with_heartbeat", _fake)
    reply = runner_service.handle_request(_request(), {**SETTINGS, "BF_RUNS_DIR": str(tmp_path)}, _free())
    assert "too much data" in reply["timeout_error"]
    assert not (tmp_path / "0123456789ab" / "attempt_1" / "artifacts").exists()


def test_many_small_files_and_low_disk_are_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(runner_service, "MAX_ATTEMPT_FILES", 5)
    for i in range(6):
        (tmp_path / str(i)).touch()
    assert runner_service.folder_too_big(tmp_path)
    monkeypatch.setattr(runner_service, "MIN_FREE_BYTES", 1 << 60)
    with pytest.raises(runner_service.Refused, match="disk"):
        runner_service.handle_request(_request(), {**SETTINGS, "BF_RUNS_DIR": str(tmp_path)}, _free())


def test_slow_and_departed_callers_do_not_hold_the_runner(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(runner_service, "REQUEST_DEADLINE_SECONDS", 0.3)
    ours, theirs = socket.socketpair()
    stop = threading.Event()

    def _drip() -> None:
        while not stop.wait(0.05):
            try:
                theirs.send(b"x")
            except OSError:
                return

    threading.Thread(target=_drip, daemon=True).start()
    started = time.monotonic()
    with pytest.raises(runner_service.Refused, match="too slow"):
        runner_service.read_request(ours)
    assert time.monotonic() - started < 2
    stop.set()
    ours.close()
    theirs.close()
    with pytest.raises(runner_service.Refused, match="caller left"):
        runner_service.handle_request(_request(), {**SETTINGS, "BF_RUNS_DIR": str(tmp_path)}, _free(), lambda: True)
    assert not list(tmp_path.iterdir())


def test_chatty_and_binary_output_is_not_mistaken_for_a_hang(tmp_path: Path) -> None:
    code = "import sys; sys.stdout.buffer.write(b'\\xff' * 500_000 + b'END')"
    exit_code, stdout, _, error = _run_with_heartbeat([sys.executable, "-c", code], tmp_path, "x", 5, 10, 0.05)
    assert (exit_code, error) == (0, None)
    assert stdout.endswith("END") and len(stdout) <= 16 * 1024


@pytest.mark.parametrize("value", ["Infinity", "1e999", "NaN", "true", '"7"', "[1]", "9" * 4000])
def test_strange_numbers_do_not_crash_a_run(tmp_path: Path, value: str) -> None:
    attempt = tmp_path / "attempt_1"

    def _fake(cmd: list[str], **_: Any) -> Any:
        body = f'{{"exit_code": 1, "failing_step": {value}, "failing_statement": "\\ud800{"y" * 5000}"}}'
        (attempt / "artifacts" / "result.json").write_text(body, encoding="utf-8")
        return SimpleNamespace(returncode=1, stdout="", stderr="e")

    record = run_in_docker("http://demo/", attempt, CHECK, run_cmd=_fake)
    assert record.failing_step is None
    assert len(record.failing_statement or "") <= 2000
    record.model_dump_json()


def test_each_folder_gets_its_own_docker_project(tmp_path: Path) -> None:
    """Two folders that share a project name or image names would replace each other's containers or code."""
    root = Path(__file__).parent.parent
    assert "\nname: bug-finder-${BF_FOLDER}\n" in (root / "compose.yaml").read_text(encoding="utf-8")
    fakes = tmp_path / "bin"
    fakes.mkdir()
    for name, answer in {"docker": "$BF_FOLDER $BF_VERSION", "id": "1000", "stat": "1000"}.items():
        (fakes / name).write_text(f'#!/bin/sh\necho "{answer}"\n', encoding="utf-8")
        (fakes / name).chmod(0o755)

    def _folder_id(folder: Path) -> str:
        env = {"PATH": f"{fakes}:{os.environ['PATH']}", "HOME": str(tmp_path)}
        return subprocess.run([folder / "bf", "status"], env=env, capture_output=True, text=True, check=True).stdout

    for name in ("one", "two"):
        (tmp_path / name).mkdir()
        shutil.copy(root / "bf", tmp_path / name)
    (tmp_path / "link").symlink_to(tmp_path / "one")
    one, two, link = (_folder_id(tmp_path / name) for name in ("one", "two", "link"))
    folder, images = one.split()
    assert len(folder) == 8 and images == folder and one != two
    assert link == one


def test_compose_does_not_override_the_model_file() -> None:
    """Listing a model under `environment` makes Compose ignore config/models.env, so none may appear there."""
    root = Path(__file__).parent.parent
    assert "_MODEL" not in (root / "compose.yaml").read_text(encoding="utf-8")
    assert "REPRODUCE_MODEL=" in (root / "config" / "models.env").read_text(encoding="utf-8")


def _talk(sock: Path, line: bytes) -> bytes:
    """Send one line to the socket and return the line that comes back."""
    with socket.socket(socket.AF_UNIX) as conn:
        conn.settimeout(5)
        conn.connect(str(sock))
        conn.sendall(line)
        with conn.makefile("rb") as handle:
            return handle.readline()


def test_the_two_ends_of_the_socket_agree_on_every_byte(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Each end is held to the same written-out line, so neither can rename or reorder a field alone."""
    request_line = (
        b'{"action": "run", "run_id": "0123456789ab", "attempt": 7, '
        b'"check": {"route": "/", "phone_screen": false, "steps": [{"action": "see", "name": "#total", "value": ""}]}}\n'
    )
    reply_line = b'{"exit_code": 1, "stdout": "out", "stderr": "err", "timeout_error": null}\n'
    finished = ContainerResult(exit_code=1, stdout="out", stderr="err", timeout_error=None)

    # The bug finder's end, against a stand-in runner that records the request and answers with the line.
    sock = tmp_path / "stand-in.sock"
    listener = socket.socket(socket.AF_UNIX)
    listener.bind(str(sock))
    listener.listen(1)
    seen: list[bytes] = []

    def _answer() -> None:
        conn, _ = listener.accept()
        with conn, conn.makefile("rb") as handle:
            seen.append(handle.readline())
            conn.sendall(reply_line)

    answering = threading.Thread(target=_answer, daemon=True)
    answering.start()
    monkeypatch.setenv(runner_client.SOCKET_ENV, str(sock))
    assert runner_client.request("run", tmp_path / "0123456789ab" / "attempt_7", CHECK) == finished
    answering.join(timeout=5)
    listener.close()
    assert seen == [request_line]
    assert runner_service.parse_request(seen[0]) == ("0123456789ab", 7, CHECK)

    # The runner's end, asked with the same request line.
    monkeypatch.setattr(runner_service, "_run_with_heartbeat", lambda *_: finished)
    sock = tmp_path / "runner.sock"
    server = runner_service.RunnerServer(str(sock), {**SETTINGS, "BF_RUNS_DIR": str(tmp_path)}, _free())
    threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()
    try:
        assert _talk(sock, request_line) == reply_line
        assert _talk(sock, request_line) == b'{"refused": "attempt already exists"}\n'
    finally:
        server.shutdown()
        server.server_close()
    with pytest.raises(runner_client.RunnerError, match="^Runner refused: attempt already exists$"):
        runner_client.parse_reply({"refused": "attempt already exists"})


def test_the_runner_keeps_the_output_it_trims_in_its_own_field(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    long = ContainerResult(exit_code=2, stdout="o" * 9000 + "OUT", stderr="e" * 9000 + "ERR", timeout_error=None)
    monkeypatch.setattr(runner_service, "_run_with_heartbeat", lambda *_: long)
    reply = runner_service.handle_request(_request(), {**SETTINGS, "BF_RUNS_DIR": str(tmp_path)}, _free())
    assert runner_client.parse_reply(json.loads(json.dumps(reply))) == ContainerResult(
        exit_code=2, stdout=("o" * 9000 + "OUT")[-8000:], stderr=("e" * 9000 + "ERR")[-8000:], timeout_error=None
    )


GOOD = {"exit_code": 1, "stdout": "out", "stderr": "err", "timeout_error": None}


@pytest.mark.parametrize(
    "reply, expected",
    [
        (GOOD, ContainerResult(1, "out", "err", None)),
        ({**GOOD, "stdout": None, "stderr": None}, ContainerResult(1, "", "", None)),
        ({**GOOD, "exit_code": "2"}, ContainerResult(2, "out", "err", None)),
        ({**GOOD, "exit_code": True}, ContainerResult(1, "out", "err", None)),
        ({**GOOD, "exit_code": 1.9}, ContainerResult(1, "out", "err", None)),
        ({**GOOD, "timeout_error": "stopped"}, ContainerResult(1, "out", "err", "stopped")),
        ({**GOOD, "timeout_error": ""}, ContainerResult(1, "out", "err", "")),
        # The next two are read as empty text. main could crash later on such a value.
        ({**GOOD, "timeout_error": 0}, ContainerResult(1, "out", "err", "")),
        ({**GOOD, "stderr": ["not text"]}, ContainerResult(1, "out", "", None)),
        ({**GOOD, "extra": 1, "refused": ""}, ContainerResult(1, "out", "err", None)),
    ],
)
def test_an_odd_runner_reply_still_gives_a_result(reply: dict[str, Any], expected: ContainerResult) -> None:
    assert runner_client.parse_reply(json.loads(json.dumps(reply))) == expected


@pytest.mark.parametrize(
    "reply, error, text",
    [
        ([GOOD], runner_client.RunnerError, "Runner refused: bad reply"),
        (None, runner_client.RunnerError, "Runner refused: bad reply"),
        ({**GOOD, "refused": "busy"}, runner_client.RunnerError, "Runner refused: busy"),
        ({"refused": ["a"]}, runner_client.RunnerError, "Runner refused: ['a']"),
        ({}, KeyError, "'exit_code'"),
        ({"exit_code": "x"}, ValueError, "invalid literal for int() with base 10: 'x'"),
        ({"exit_code": 1, "stderr": "", "timeout_error": None}, KeyError, "'stdout'"),
        ({"exit_code": 1, "stdout": "", "timeout_error": None}, KeyError, "'stderr'"),
        ({"exit_code": 1, "stdout": "", "stderr": ""}, KeyError, "'timeout_error'"),
        ({**GOOD, "exit_code": None}, TypeError, str(pytest.raises(TypeError, int, None).value)),
        ({**GOOD, "exit_code": [1]}, TypeError, str(pytest.raises(TypeError, int, [1]).value)),
    ],
)
def test_a_reply_that_cannot_be_read_fails_as_before(reply: Any, error: type[Exception], text: str) -> None:
    with pytest.raises(error) as raised:
        runner_client.parse_reply(json.loads(json.dumps(reply)))
    assert str(raised.value) == text
