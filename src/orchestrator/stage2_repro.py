"""Stage 2 coordinator: investigate -> Gate 2A -> reproduce -> classify -> Gate 2B."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Callable

from langsmith import traceable

from src.orchestrator.classify import run_classify
from src.orchestrator.event_logger import EventLogger
from src.orchestrator.gates import Stage2Result
from src.orchestrator.investigate import run_investigate
from src.orchestrator.reproduce import run_reproduce
from src.orchestrator.stage2_schemas import DiagnosticReport, ProofMatch, TriageTag
from src.orchestrator.state import SharedState
from src.sandbox.docker_runner import run_in_docker
from src.sandbox.results import ReproProof


@traceable(name="stage2_repro_classify", run_type="chain")
def run_stage2(
    state: SharedState,
    repo_root: str | Path,
    target_url: str,
    artifacts_dir: str | Path,
    model: Any = None,
    logger: EventLogger | None = None,
    max_search_turns: int = 8,
    max_repro_retries: int = 2,
    runner_fn: Callable[..., ReproProof] = run_in_docker,
    prompt_versions: dict[str, str] | None = None,
) -> Stage2Result:
    """Coordinate independent investigate, reproduce, and classify stages with early exit."""
    versions = prompt_versions or {}
    inv_result = run_investigate(
        state, repo_root, model=model, logger=logger, max_turns=max_search_turns,
        prompt_version=versions.get("investigate_codebase"),
    )
    if not inv_result.proceed_to_reproduce:
        diagnosis = DiagnosticReport(
            proof_match=ProofMatch.UNCLEAR,
            reproduced=False,
            triage_tag=TriageTag.UNREPRODUCIBLE,
            confidence=0.0,
            guilty_files=[],
            evidence_summary=inv_result.summary.reason or "No actionable codebase findings.",
        )
        state["diagnosis"] = diagnosis.model_dump(mode="json")
        result = Stage2Result(diagnosis=diagnosis)
        state["status"] = result.status
        return result

    run_reproduce(
        state, target_url, artifacts_dir,
        model=model, logger=logger, max_retries=max_repro_retries, runner_fn=runner_fn,
        prompt_version=versions.get("generate_repro_script"),
    )
    return run_classify(
        state, model=model, logger=logger,
        prompt_version=versions.get("classify_bug_diagnosis"),
    )
