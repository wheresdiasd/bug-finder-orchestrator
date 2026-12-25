"""Pin the project's safety settings, so weakening one fails the build."""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import yaml
from pydantic import ValidationError

from src.orchestrator import investigate
from src.orchestrator.classify import run_classify
from src.orchestrator.event_logger import EventLogger
from src.orchestrator.gates import GateClosedError, Stage2Result
from src.orchestrator.reproduce import run_reproduce
from src.orchestrator.schemas import BugIntent, BugReportInput
from src.orchestrator.stage2_schemas import (
    DiagnosticReport,
    InvestigationFindings,
    InvestigationSummary,
    TriageTag,
)
from src.orchestrator.state import SharedState, create_initial_state
from src.sandbox.docker_runner import run_in_docker
from src.sandbox.launch import build_docker_command
from src.sandbox.results import ReproOutcome, ReproProof
from src.sandbox.script_validator import InvalidScriptError, ValidatedScript

ROOT = Path(__file__).parent.parent
SERVICES: dict[str, Any] = yaml.safe_load((ROOT / "compose.yaml").read_text(encoding="utf-8"))["services"]
DOCKER_SOCKET = "/var/run/docker.sock"


def _state() -> SharedState:
    state = create_initial_state(BugReportInput(text="Pay does nothing"), run_id="run-protect")
    state["intent"] = BugIntent(
        page="/", expected_behavior="Pays", actual_behavior="Nothing", possible_failure="Broken handler"
    )
    return state


@pytest.mark.parametrize("name", ["bug-finder", "runner", "website"])
def test_services_drop_privileges(name: str) -> None:
    service = SERVICES[name]
    assert service["cap_drop"] == ["ALL"]
    assert "no-new-privileges:true" in service["security_opt"]
    assert not service.get("privileged") and "cap_add" not in service


@pytest.mark.parametrize("name", ["bug-finder", "runner"])
def test_our_services_are_read_only_and_not_root(name: str) -> None:
    assert SERVICES[name]["read_only"] is True
    assert SERVICES[name]["user"] == "${BF_UID}:${BF_GID}"


@pytest.mark.parametrize("name", ["runner", "website", "sandbox"])
def test_services_without_keys_have_no_network(name: str) -> None:
    assert SERVICES[name]["network_mode"] == "none"


def test_no_service_has_both_keys_and_docker() -> None:
    with_docker = {name for name, s in SERVICES.items() if DOCKER_SOCKET in str(s.get("volumes", []))}
    with_keys = {name for name, s in SERVICES.items() if "_API_KEY" in str(s.get("environment", {}))}
    assert with_docker == {"runner"}
    assert with_keys == {"bug-finder"}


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


@pytest.mark.parametrize(("match", "proceeds"), [("same_failure", True), ("different_failure", False), ("unclear", False)])
def test_a_check_that_does_not_match_the_report_goes_to_a_human(match: str, proceeds: bool) -> None:
    state = _state()
    state["scratchpad"]["investigation"] = InvestigationSummary(
        findings=InvestigationFindings(selectors=["#pay"], repro_hypothesis="Click Pay")
    ).model_dump(mode="json")
    state["scratchpad"]["repro_proof"] = ReproProof(
        outcome=ReproOutcome.ASSERTION_FAILED, exit_code=1, repro_script_path="repro.py", artifacts_dir="artifacts"
    ).model_dump(mode="json")
    diagnosis = DiagnosticReport(
        proof_match=match,
        reproduced=True, triage_tag=TriageTag.UI_FUNCTIONAL, confidence=0.9, evidence_summary="Pay failed"
    )
    model = SimpleNamespace(
        with_structured_output=lambda schema: SimpleNamespace(invoke=lambda messages: diagnosis)
    )
    assert run_classify(state, model=model).proceed_to_stage3 is proceeds


def test_missing_model_answers_never_pass_a_gate() -> None:
    fields = DiagnosticReport.model_fields
    assert fields["confidence"].is_required()
    assert fields["reproduced"].is_required()
    assert fields["proof_match"].is_required()
    # Treating a bug as a UI bug is the stricter path: it needs verified selectors.
    assert InvestigationFindings(repro_hypothesis="x").is_ui_bug is True


def test_investigation_agent_is_read_only(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[str, Any] = {}

    def _capture(*args: Any, **kwargs: Any) -> None:
        seen.update(kwargs)
        raise RuntimeError("stop here")

    monkeypatch.setattr(investigate, "create_repo_agent", _capture)
    with pytest.raises(RuntimeError, match="stop here"):
        investigate.run_investigate(_state(), tmp_path, model=object())
    assert seen["read_only"] is True


def test_only_the_sandbox_says_which_script_ran() -> None:
    """The fixer will rerun this script as proof, so the model must not be able to choose it."""
    assert "repro_script_path" not in DiagnosticReport.model_fields
    diagnosis = DiagnosticReport(
        proof_match="same_failure",
        reproduced=True, triage_tag=TriageTag.UI_FUNCTIONAL, confidence=0.9, evidence_summary="e"
    )
    proof = ReproProof(
        outcome=ReproOutcome.ASSERTION_FAILED, exit_code=1, repro_script_path="real.py", artifacts_dir="a"
    )
    assert Stage2Result(diagnosis=diagnosis, proof=proof).repro_script_path == "real.py"
    assert Stage2Result(diagnosis=diagnosis).proceed_to_stage3 is False, "no proof, no fix"


@pytest.mark.parametrize("decision", [{"proceed_to_stage3": True}, {"status": "complete"}])
def test_a_decision_cannot_be_passed_in(decision: dict[str, Any]) -> None:
    diagnosis = DiagnosticReport(
        proof_match="same_failure",
        reproduced=False, triage_tag=TriageTag.OTHER, confidence=0.0, evidence_summary="e"
    )
    with pytest.raises(ValidationError):
        Stage2Result(diagnosis=diagnosis, **decision)


def test_reproduction_cannot_start_after_a_stop(tmp_path: Path) -> None:
    state = _state()
    state["scratchpad"]["investigation"] = InvestigationSummary(findings=None, reason="nothing").model_dump(mode="json")
    with pytest.raises(GateClosedError):
        run_reproduce(state, "http://demo/", tmp_path, model=object())


def test_sandbox_accepts_only_validated_scripts(tmp_path: Path) -> None:
    def _never(*args: Any, **kwargs: Any) -> None:
        pytest.fail("Docker was called")

    with pytest.raises(TypeError, match="ValidatedScript"):
        run_in_docker("http://demo/", tmp_path, "def repro(page, url): pass", run_cmd=_never)  # type: ignore[arg-type]
    with pytest.raises(InvalidScriptError, match="os"):
        ValidatedScript("import os\ndef repro(page, url): pass")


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
    ("proof_changes", "answer_changes", "reason"),
    [
        (None, {}, "nothing_was_run"),
        ({"outcome": ReproOutcome.PASSED}, {}, "not_reproduced"),
        ({}, {"proof_match": "different_failure"}, "proof_does_not_match_report"),
        ({}, {"proof_match": "unclear"}, "proof_does_not_match_report"),
        ({}, {"triage_tag": TriageTag.INFRA_DEPENDENCY}, "not_a_code_bug"),
        ({}, {}, None),
    ],
)
def test_gate_2b_gives_one_reason_to_stop(
    proof_changes: dict[str, Any] | None, answer_changes: dict[str, Any], reason: str | None
) -> None:
    answer = {
        "proof_match": "same_failure", "reproduced": True, "triage_tag": TriageTag.UI_FUNCTIONAL,
        "confidence": 0.9, "evidence_summary": "Pay failed",
    }
    proof = None if proof_changes is None else ReproProof(
        **{"outcome": ReproOutcome.ASSERTION_FAILED, "exit_code": 1, "repro_script_path": "r.py", "artifacts_dir": "a"}
        | proof_changes
    )
    result = Stage2Result(diagnosis=DiagnosticReport(**answer | answer_changes), proof=proof)
    assert result.stop_reason == reason
    assert result.proceed_to_stage3 is (reason is None)


@pytest.mark.parametrize(
    "body",
    [
        "def repro(page, target_url):\n    assert False\n",
        "def repro(page, target_url):\n    raise AssertionError('bug')\n",
        "def check(page):\n    expect(page.locator('#x')).to_be_enabled()\ndef repro(page, target_url):\n    check(page)\n",
        "def repro(page, target_url):\n    def check():\n        pass\n    check()\n",
        "class Helper:\n    pass\ndef repro(page, target_url):\n    pass\n",
    ],
)
def test_scripts_cannot_fake_a_failure(body: str) -> None:
    with pytest.raises(InvalidScriptError):
        ValidatedScript(body)


def test_classifier_sees_the_script_that_ran() -> None:
    proof = ReproProof(outcome=ReproOutcome.ASSERTION_FAILED, exit_code=1, repro_script_path="r.py", artifacts_dir="a")
    state = _state()
    state["scratchpad"].update(
        investigation=InvestigationSummary().model_dump(mode="json"),
        repro_proof=proof.model_dump(mode="json"),
        repro_history=[{"script_code": "FIRST SCRIPT"}, {"script_code": "LAST SCRIPT"}],
    )
    seen: list[Any] = []

    def _answer(messages: list[Any]) -> DiagnosticReport:
        seen.extend(messages)
        return DiagnosticReport(
            proof_match="unclear", reproduced=True, triage_tag=TriageTag.OTHER, confidence=0.1, evidence_summary="x"
        )

    run_classify(state, model=SimpleNamespace(with_structured_output=lambda schema: SimpleNamespace(invoke=_answer)))
    assert "LAST SCRIPT" in seen[1].content and "FIRST SCRIPT" not in seen[1].content
