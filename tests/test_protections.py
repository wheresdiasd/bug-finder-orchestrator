"""Pin the project's safety settings, so weakening one fails the build."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import yaml

from src.orchestrator import investigate
from src.orchestrator.classify import run_classify
from src.orchestrator.schemas import BugIntent, BugReportInput
from src.orchestrator.stage2_schemas import (
    DiagnosticReport,
    InvestigationFindings,
    InvestigationSummary,
    ReproOutcome,
    ReproProof,
    TriageTag,
)
from src.orchestrator.state import SharedState, create_initial_state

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


@pytest.mark.parametrize(("confidence", "proceeds"), [(0.59, False), (0.6, True)])
def test_low_confidence_diagnosis_goes_to_a_human(confidence: float, proceeds: bool) -> None:
    state = _state()
    state["scratchpad"]["investigation"] = InvestigationSummary(
        findings=InvestigationFindings(selectors=["#pay"], repro_hypothesis="Click Pay")
    ).model_dump(mode="json")
    state["scratchpad"]["repro_proof"] = ReproProof(
        outcome=ReproOutcome.ASSERTION_FAILED, exit_code=1, repro_script_path="repro.py", artifacts_dir="artifacts"
    ).model_dump(mode="json")
    diagnosis = DiagnosticReport(
        reproduced=True, triage_tag=TriageTag.UI_FUNCTIONAL, confidence=confidence, evidence_summary="Pay failed"
    )
    model = SimpleNamespace(
        with_structured_output=lambda schema: SimpleNamespace(invoke=lambda messages: diagnosis)
    )
    assert run_classify(state, model=model).proceed_to_stage3 is proceeds


def test_missing_model_answers_never_pass_a_gate() -> None:
    fields = DiagnosticReport.model_fields
    assert fields["confidence"].is_required()
    assert fields["reproduced"].is_required()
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
