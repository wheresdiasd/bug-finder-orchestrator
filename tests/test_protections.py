"""Pin the project's safety settings, so weakening one fails the build."""

from __future__ import annotations

import ast
import json
import os
import subprocess
import tomllib
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import yaml
from pydantic import ValidationError

from src.orchestrator import investigate
from src.orchestrator.classify import run_classify
from src.orchestrator.event_logger import EventLogger
from src.orchestrator.gates import RunResult
from src.orchestrator.schemas import ReportSummary, BugReportInput, RunStatus, StageName
from src.orchestrator.stage2_schemas import (
    Attempt,
    SuspectedCode,
    CodeQuote,
    FailureOpinion,
    QuoteCheckedCode,
    StageFailure,
    TriageTag,
)
from src.orchestrator.state import SharedState, create_initial_state
from src.sandbox.check_spec import InvalidCheckSpecError, parse_check_spec
from src.sandbox.docker_runner import run_in_docker
from src.sandbox.launch import build_docker_command
from src.sandbox.results import AttemptOutcome, BrowserRecord

ROOT = Path(__file__).parent.parent
SERVICES: dict[str, Any] = yaml.safe_load((ROOT / "compose.yaml").read_text(encoding="utf-8"))["services"]
DOCKER_SOCKET = "/var/run/docker.sock"


def _state() -> SharedState:
    state = create_initial_state(BugReportInput(text="Pay does nothing"), run_id="run-protect")
    state["summary"] = ReportSummary(
        page="/", expected_behavior="Pays", actual_behavior="Nothing", possible_failure="Broken handler"
    )
    return state


def _way(outcome: AttemptOutcome = AttemptOutcome.ASSERTION_FAILED, path: str = "r.py", script: str = "") -> Attempt:
    record = BrowserRecord(outcome=outcome, exit_code=1, repro_script_path=path, artifacts_dir="a")
    failed = None if outcome == AttemptOutcome.PASSED else 0
    return Attempt(label="page", steps=["click pay"], failed_step=failed, script=script, record=record)


def _judge(**changes: Any) -> FailureOpinion:
    answer = {"problem_match": "same_problem", "triage_tag": TriageTag.UI_FUNCTIONAL, "confidence": 0.9, "evidence_summary": "e"}
    return FailureOpinion(**answer | changes)


CHECKED_CODE = QuoteCheckedCode(causes=[CodeQuote(file="pay.js", quote="onClick={() => {}}", why="Does nothing")])


@pytest.mark.parametrize("name", ["bug-finder", "runner", "website", "recorder"])
def test_services_drop_privileges(name: str) -> None:
    service = SERVICES[name]
    assert service["cap_drop"] == ["ALL"]
    assert "no-new-privileges:true" in service["security_opt"]
    assert not service.get("privileged") and "cap_add" not in service


@pytest.mark.parametrize("name", ["bug-finder", "runner", "recorder"])
def test_our_services_are_read_only_and_not_root(name: str) -> None:
    assert SERVICES[name]["read_only"] is True
    assert SERVICES[name]["user"] == "${BF_UID}:${BF_GID}"


@pytest.mark.parametrize("name", ["runner", "website", "sandbox", "recorder"])
def test_services_without_keys_have_no_network(name: str) -> None:
    assert SERVICES[name]["network_mode"] == "none"


def test_no_service_has_both_keys_and_docker() -> None:
    with_docker = {name for name, s in SERVICES.items() if DOCKER_SOCKET in str(s.get("volumes", []))}
    with_identity = {name for name, s in SERVICES.items() if "BF_IDENTITY_DIR" in str(s)}
    assert with_docker == {"runner"}
    assert with_identity == {"bug-finder"}


def test_the_recorder_has_no_keys_and_writes_only_records() -> None:
    """It reads what an untrusted container printed, so it gets nothing that a bad line could misuse."""
    recorder = SERVICES["recorder"]
    assert recorder["profiles"] == ["record"] and recorder["image"] == SERVICES["bug-finder"]["image"]
    assert "env_file" not in recorder and "environment" not in recorder and "build" not in recorder
    assert "BF_IDENTITY_DIR" not in str(recorder) and DOCKER_SOCKET not in str(recorder)
    assert recorder["volumes"] == ["${BF_RECORDS_DIR}:${BF_RECORDS_DIR}:rw", "${BF_RUNS_DIR}:${BF_RUNS_DIR}:ro"]
    assert (recorder["mem_limit"], recorder["pids_limit"]) == ("512m", 128)


def test_compose_passes_no_keys() -> None:
    """The bug finder reads its keys from Google. No container may get one from the shell or .env."""
    names = {name for s in SERVICES.values() for name in s.get("environment", {})}
    assert not [name for name in names if name.endswith(("KEY", "TOKEN", "SECRET", "PASSWORD"))]
    assert [s["env_file"] for s in SERVICES.values() if "env_file" in s] == [["config/models.env"]]
    assert "_API_KEY" not in (ROOT / "compose.yaml").read_text(encoding="utf-8")
    assert SERVICES["bug-finder"]["environment"]["BF_KEY_SOURCE"] == "google"


def test_tracing_needs_no_env_file() -> None:
    settings = SERVICES["bug-finder"]["environment"]
    assert settings["LANGSMITH_TRACING"] == "${LANGSMITH_TRACING:-true}"
    assert settings["LANGSMITH_PROJECT"] == "${LANGSMITH_PROJECT:-bug-finder-orchestrator}"
    # The LangSmith account is in the EU, and its key is refused at the default US address.
    assert settings["LANGSMITH_ENDPOINT"] == "${LANGSMITH_ENDPOINT:-https://eu.api.smith.langchain.com}"


def _launch(tmp_path: Path, *, customer: str | None = "acme\n", site: bool = True) -> subprocess.CompletedProcess[str]:
    """Do `./bf run` with a fake docker command, a started website and a customer name."""
    fake_docker = (
        "echo docker was called\n"
        'case "$*" in *recorder*)\n'
        '  run_id=""; prev=""\n'
        '  for arg in "$@"; do\n'
        '    [ "$prev" = "--run-id" ] && run_id="$arg"\n'
        '    prev="$arg"\n'
        '  done\n'
        '  [ -n "$run_id" ] && printf "{}\\n" > "$BF_RECORDS_DIR/$run_id.json"\n'
        "  ;;\n"
        "esac"
    )
    for name, body in {"id": "echo 1000", "stat": "echo 0", "docker": fake_docker}.items():
        (tmp_path / name).write_text(f"#!/bin/sh\n{body}\n", encoding="utf-8")
        (tmp_path / name).chmod(0o755)
    data = tmp_path / "data"
    data.mkdir(exist_ok=True)
    if site:
        started = {"application": "demo", "app_commit": "0123456789ab", "site_tag": "main-0123456789ab"}
        (data / "current-site.json").write_text(json.dumps(started) + "\n", encoding="utf-8")
    customer_dir = tmp_path / "customer"
    customer_dir.mkdir(exist_ok=True)
    if customer is not None:
        (customer_dir / "customer").write_text(customer, encoding="utf-8")
    env = {
        "PATH": f"{tmp_path}:{os.environ['PATH']}",
        "BF_DATA_DIR": str(data),
        "HOME": str(tmp_path),
        "BF_CUSTOMER_DIR": str(customer_dir),
    }
    return subprocess.run(["bash", str(ROOT / "bf"), "run", "r"], env=env, capture_output=True, text=True, timeout=10)


def test_launcher_stops_without_the_certificate(tmp_path: Path) -> None:
    done = _launch(tmp_path)
    assert done.returncode == 1
    assert "credential-config.json" in done.stderr and "docker was called" not in done.stdout


@pytest.mark.parametrize(("days", "warns"), [(29, True), (31, False)])
def test_launcher_warns_before_the_certificate_expires(tmp_path: Path, days: int, warns: bool) -> None:
    folder = tmp_path / ".config/bug-finder-identity"
    folder.mkdir(parents=True)
    for name in ("credential-config.json", "certificate-config.json"):
        (folder / name).write_text("{}", encoding="utf-8")
    subprocess.run(
        ["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-subj", "/CN=test", "-days", str(days),
         "-keyout", str(folder / "private-key.pem"), "-out", str(folder / "certificate.pem")],
        check=True, capture_output=True,
    )
    done = _launch(tmp_path)
    assert done.returncode == 0 and "docker was called" in done.stdout
    assert ("within 30 days" in done.stderr) is warns


@pytest.mark.parametrize(
    ("customer", "said"),
    [(None, "Missing"), ("", "one name"), ("Acme\n", "one name"), ("acme\nother\n", "one name"), ("../x\n", "one name")],
)
def test_launcher_stops_without_a_customer_name(tmp_path: Path, customer: str | None, said: str) -> None:
    """Every record names its customer, so a run without one must not start or cost anything."""
    done = _launch(tmp_path, customer=customer)
    assert done.returncode == 1
    assert said in done.stderr and "docker was called" not in done.stdout


def test_launcher_stops_when_records_cannot_be_written(tmp_path: Path) -> None:
    records = tmp_path / "data" / "records"
    records.mkdir(parents=True)
    records.chmod(0o555)
    try:
        done = _launch(tmp_path)
    finally:
        records.chmod(0o755)
    assert done.returncode == 1
    assert "Can't write run records" in done.stderr and "docker was called" not in done.stdout
    assert list(records.iterdir()) == []


def test_launcher_stops_without_a_started_website(tmp_path: Path) -> None:
    done = _launch(tmp_path, site=False)
    assert done.returncode == 1
    assert "Start a website first" in done.stderr and "docker was called" not in done.stdout


def test_bug_finder_can_only_read_its_folders() -> None:
    assert all(volume.endswith(":ro") for volume in SERVICES["bug-finder"]["volumes"])


def test_docker_images_copy_only_allowed_files() -> None:
    lines = (ROOT / ".dockerignore").read_text(encoding="utf-8").splitlines()
    rules = [line for line in lines if line.strip() and not line.startswith("#")]
    assert rules[0] == "*"
    assert {rule for rule in rules if rule.startswith("!")} == {"!pyproject.toml", "!uv.lock", "!src"}
    assert {"**/.env", "**/.env.*"} <= set(rules)


def test_launcher_refuses_root(tmp_path: Path) -> None:
    # Fake commands, so this never reaches the real Docker even if the guard is gone.
    for name, body in {"id": "echo 0", "stat": "echo 0", "docker": "exit 0"}.items():
        (tmp_path / name).write_text(f"#!/bin/sh\n{body}\n", encoding="utf-8")
        (tmp_path / name).chmod(0o755)
    env = {"PATH": f"{tmp_path}:{os.environ['PATH']}", "BF_DATA_DIR": str(tmp_path / "data")}
    done = subprocess.run(["bash", str(ROOT / "bf"), "status"], env=env, capture_output=True, text=True, timeout=10)
    assert done.returncode == 1
    assert "not root" in done.stderr


def test_missing_model_answers_never_pass_a_gate() -> None:
    fields = FailureOpinion.model_fields
    assert all(fields[name].is_required() for name in ("confidence", "problem_match", "triage_tag"))


def test_investigation_agent_is_read_only(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[str, Any] = {}

    def _capture(*args: Any, **kwargs: Any) -> None:
        seen.update(kwargs)
        raise RuntimeError("stop here")

    monkeypatch.setattr(investigate, "create_repo_agent", _capture)
    with pytest.raises(RuntimeError, match="stop here"):
        investigate.run_investigate(_state(), tmp_path, _way(), _judge(), [], model=object())
    assert seen["read_only"] is True


def test_repo_agent_exposes_no_delegation_or_execution_tools(tmp_path: Path) -> None:
    """The codebase search agent must never bind `task` (subagents) or `execute` (shell)."""
    from langchain_core.language_models.chat_models import BaseChatModel
    from langchain_core.messages import AIMessage
    from langchain_core.outputs import ChatGeneration, ChatResult

    from src.orchestrator.repo_agent import create_repo_agent

    class _ProbeModel(BaseChatModel):
        bound_tools: list[str] = []

        def _generate(self, messages: Any, stop: Any = None, run_manager: Any = None, **kwargs: Any) -> ChatResult:
            return ChatResult(generations=[ChatGeneration(message=AIMessage(content="ok"))])

        def bind_tools(self, tools: Any, **kwargs: Any) -> _ProbeModel:
            self.bound_tools = [getattr(t, "name", str(t)) for t in tools]
            return self

        @property
        def _llm_type(self) -> str:
            return "probe"

    model = _ProbeModel()
    agent = create_repo_agent(tmp_path, model, system_prompt="Inspect.", read_only=True)
    agent.invoke({"messages": [{"role": "user", "content": "Check"}]})
    assert "task" not in model.bound_tools
    assert "execute" not in model.bound_tools
    tool_node = agent.nodes["tools"]
    registered_tools = set(tool_node.bound.tools_by_name)
    assert "task" not in registered_tools
    assert "execute" not in registered_tools


@pytest.mark.parametrize("failed_step", [-1, 2])
def test_a_failed_step_is_the_position_of_one_of_the_steps(failed_step: int) -> None:
    """`describe` and the judge's prompt name the failed step by this position, so one outside the list is refused."""
    way = _way()
    steps = ["open page", "click pay"]
    for inside in (None, 0, 1):
        assert Attempt(label="page", steps=steps, failed_step=inside, script="", record=way.record).failed_step == inside
    with pytest.raises(ValidationError, match="failed_step must be the position of one of the steps"):
        Attempt(label="page", steps=steps, failed_step=failed_step, script="", record=way.record)


def test_only_the_sandbox_says_which_script_ran() -> None:
    """A later fix step would rerun this script, so the model must not be able to choose it."""
    assert "repro_script_path" not in FailureOpinion.model_fields
    result = RunResult(ways=[_way(AttemptOutcome.PASSED, "ok.py"), _way(path="real.py")], opinion=_judge(), suspected_code=CHECKED_CODE)
    assert result.repro_script_path == "real.py" and result.stop_reason is None
    assert RunResult(opinion=_judge(), suspected_code=CHECKED_CODE).stop_reason == "nothing_was_run", "nothing ran, so no fix"


def _unchecked_code_uses(source: str, quote_check: str | None = None) -> list[int]:
    """Lines that use QuoteCheckedCode as more than a type. Inside the function `quote_check` it may be built."""
    tree = ast.parse(source)
    allowed: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef):
            notes = [arg.annotation for arg in ast.walk(node.args) if isinstance(arg, ast.arg)] + [node.returns]
            if node.name == quote_check:
                notes += node.body
        elif isinstance(node, ast.AnnAssign):
            notes = [node.annotation]
        else:
            continue
        allowed.update(id(inner) for note in notes if note is not None for inner in ast.walk(note))
    names = [
        n
        for n in ast.walk(tree)
        if (isinstance(n, ast.Name) and n.id == "QuoteCheckedCode" or isinstance(n, ast.Attribute) and n.attr == "QuoteCheckedCode")
        and id(n) not in allowed
    ]
    renamed = [n for n in ast.walk(tree) if isinstance(n, ast.alias) and n.name == "QuoteCheckedCode" and n.asname]
    return sorted(node.lineno for node in names + renamed)


def test_only_the_quote_check_builds_quote_checked_code() -> None:
    """Gate 2 names suspected files from a QuoteCheckedCode, so a model's own answer must never become one."""
    for folder in ("src", "prompt_checks"):
        for path in sorted((ROOT / folder).rglob("*.py")):
            in_check = "_quote_checked" if path.name == "investigate.py" else None
            lines = _unchecked_code_uses(path.read_text(encoding="utf-8"), in_check)
            assert not lines, f"{path}: lines {lines} use QuoteCheckedCode outside the quote check"
    with pytest.raises(ValidationError):
        RunResult(ways=[_way()], opinion=_judge(), suspected_code=SuspectedCode(causes=CHECKED_CODE.causes))


@pytest.mark.parametrize(
    "source",
    [
        "x = QuoteCheckedCode(causes=[])",
        "x = QuoteCheckedCode.model_validate(answer)",
        "x = QuoteCheckedCode.model_construct(causes=[])",
        "make = QuoteCheckedCode",
        "from src.orchestrator import stage2_schemas as sc\nx = sc.QuoteCheckedCode(causes=[])",
        "import src.orchestrator.stage2_schemas\nmake = src.orchestrator.stage2_schemas.QuoteCheckedCode",
        "from src.orchestrator.stage2_schemas import QuoteCheckedCode as C",
        "class Mine(QuoteCheckedCode): ...",
        "def f() -> QuoteCheckedCode:\n    return QuoteCheckedCode()",
    ],
)
def test_the_quote_checked_code_check_catches_every_form(source: str) -> None:
    assert _unchecked_code_uses(source)
    assert not _unchecked_code_uses("def f(c: QuoteCheckedCode) -> QuoteCheckedCode | None:\n    x: QuoteCheckedCode = c\n    return x")
    assert not _unchecked_code_uses("def f(c: sc.QuoteCheckedCode) -> sc.QuoteCheckedCode | None:\n    x: sc.QuoteCheckedCode = c\n    return x")


@pytest.mark.parametrize(
    "decision",
    [
        {"status": "complete"},
        {"problem_seen": True},
        {"suspected_files": ["a.js"]},
        {"stop_reason": None},
        {"rounds_tried": {"round_1": ["x"]}},
    ],
)
def test_a_decision_cannot_be_passed_in(decision: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        RunResult(ways=[_way()], opinion=_judge(), **decision)


@pytest.mark.parametrize(
    ("stage", "expected_reason"),
    [
        (StageName.REPRODUCE, "reproduce_failed"),
        (StageName.CLASSIFY, "classify_failed"),
        (StageName.INVESTIGATE, "code_search_failed"),
    ],
)
def test_stage_error_never_looks_like_full_success(
    stage: StageName, expected_reason: str
) -> None:
    failure = StageFailure(stage=stage, error_type="ModelRateLimitError", error="429")
    result = RunResult(ways=[_way()], opinion=_judge(), suspected_code=CHECKED_CODE, stage_error=failure)
    assert result.stop_reason == expected_reason
    assert result.status == RunStatus.FAILED
    assert result.wrong_steps_because is None


def test_stage_failure_redacts_secrets_before_truncation(monkeypatch: pytest.MonkeyPatch) -> None:
    secret = "made-up-boundary-secret-value"
    monkeypatch.setenv("BOUNDARY_API_KEY", secret)
    raw = ("x" * 990) + secret + " tail"
    failure = StageFailure.from_exception(StageName.INVESTIGATE, TimeoutError(raw))
    assert secret not in failure.error
    assert "made-up-boundary" not in failure.error
    assert "[hidden]" in failure.error
    assert failure.error.endswith("...[truncated]")


def test_sandbox_accepts_only_check_specs(tmp_path: Path) -> None:
    def _never(*args: Any, **kwargs: Any) -> None:
        pytest.fail("Docker was called")

    with pytest.raises(TypeError, match="CheckSpec"):
        run_in_docker("http://demo/", tmp_path, "def repro(page, url): pass", run_cmd=_never)  # type: ignore[arg-type]
    with pytest.raises(InvalidCheckSpecError):
        parse_check_spec({"route": "https://evil.example/", "phone_screen": False, "steps": []})


def test_sandbox_has_no_network_unless_one_is_chosen(tmp_path: Path) -> None:
    cmd = build_docker_command("http://demo/", tmp_path)
    assert cmd[cmd.index("--network") + 1] == "none"


def test_event_log_hides_keys(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SOME_API_KEY", "unusual/key+format")
    log = tmp_path / "events.jsonl"
    text = "used unusual/key+format and sk-" + "a1b2" * 6
    EventLogger(log).log("run", "stage", "event", {"error": text, "nested": [{"x": text}]})
    line = log.read_text(encoding="utf-8")
    assert "unusual/key" not in line and "sk-a1b2" not in line
    assert json.loads(line)["payload"]["error"] == "used [hidden] and [hidden]"


@pytest.mark.parametrize(
    ("outcome", "judged", "code", "reason"),
    [
        (None, _judge(), CHECKED_CODE, "nothing_was_run"),
        (AttemptOutcome.PASSED, _judge(), CHECKED_CODE, "problem_not_seen"),
        (AttemptOutcome.SETUP_BLOCKED, _judge(), CHECKED_CODE, "setup_problem"),
        (AttemptOutcome.SCRIPT_ERROR, _judge(), CHECKED_CODE, "could_not_test"),
        (AttemptOutcome.ENV_ERROR, _judge(), CHECKED_CODE, "could_not_test"),
        (AttemptOutcome.ASSERTION_FAILED, None, CHECKED_CODE, "not_judged"),
        (AttemptOutcome.ASSERTION_FAILED, _judge(triage_tag="config_env"), CHECKED_CODE, "setup_problem"),
        (AttemptOutcome.ASSERTION_FAILED, _judge(triage_tag="infra_dependency"), CHECKED_CODE, "setup_problem"),
        (AttemptOutcome.ASSERTION_FAILED, _judge(problem_match="different_problem"), CHECKED_CODE, "different_problem"),
        (AttemptOutcome.ASSERTION_FAILED, _judge(problem_match="unclear"), CHECKED_CODE, "different_problem"),
        (AttemptOutcome.ASSERTION_FAILED, _judge(triage_tag="other"), CHECKED_CODE, "not_a_code_bug"),
        (AttemptOutcome.ASSERTION_FAILED, _judge(), None, "code_not_found"),
        (AttemptOutcome.ASSERTION_FAILED, _judge(), CHECKED_CODE, None),
    ],
)
def test_gate_2_gives_one_reason_to_stop(
    outcome: AttemptOutcome | None, judged: FailureOpinion | None, code: SuspectedCode | None, reason: str | None
) -> None:
    result = RunResult(ways=[_way(outcome)] if outcome else [], opinion=judged, suspected_code=code)
    assert result.stop_reason == reason
    assert (result.status == RunStatus.COMPLETE) is (reason is None)
    assert result.problem_seen is (reason in (None, "code_not_found"))


@pytest.mark.parametrize(
    "raw_spec",
    [
        {"route": "/", "phone_screen": False, "steps": [{"action": "assert", "name": "#x", "value": "False"}]},
        {"route": "/", "phone_screen": False, "steps": [{"action": "raise", "name": "#x", "value": "bug"}]},
        {"route": "/", "phone_screen": False, "steps": [{"action": "evaluate", "name": "", "value": "1+1"}]},
        {"route": "/", "phone_screen": False, "steps": [{"action": "click", "name": "#x", "value": ""}]},
        {"route": "/", "phone_screen": False, "steps": []},
    ],
)
def test_check_specs_cannot_fake_a_failure(raw_spec: dict[str, Any]) -> None:
    with pytest.raises(InvalidCheckSpecError):
        parse_check_spec(raw_spec)


def test_classifier_sees_the_script_that_failed() -> None:
    seen: list[Any] = []

    def _answer(messages: list[Any]) -> FailureOpinion:
        seen.extend(messages)
        return _judge()

    ways = [_way(AttemptOutcome.PASSED, script="WORKING SCRIPT"), _way(script="FAILED SCRIPT")]
    model = SimpleNamespace(with_structured_output=lambda schema: SimpleNamespace(invoke=_answer))
    run_classify(_state(), ways, model=model)
    assert "FAILED SCRIPT" in seen[1].content and "WORKING SCRIPT" not in seen[1].content


def test_playwright_version_matches_lockfile() -> None:
    lock = tomllib.loads((ROOT / "uv.lock").read_text(encoding="utf-8"))
    versions = [pkg["version"] for pkg in lock["package"] if pkg["name"] == "playwright"]
    assert len(versions) == 1
    lines = (ROOT / "docker/playwright-sandbox/Dockerfile").read_text(encoding="utf-8").splitlines()
    arg_default = f"ARG PLAYWRIGHT_VERSION={versions[0]}"
    from_line = "FROM mcr.microsoft.com/playwright/python:v${PLAYWRIGHT_VERSION}-noble"
    assert arg_default in lines
    assert from_line in lines
    assert lines.index(arg_default) < lines.index(from_line) < lines.index("ARG PLAYWRIGHT_VERSION")
    install_lines = [line for line in lines if "playwright==" in line]
    assert install_lines == ["RUN pip install --no-cache-dir playwright==${PLAYWRIGHT_VERSION}"]
