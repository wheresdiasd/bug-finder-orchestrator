"""Stage execution targets adapting synthetic check inputs to orchestrator stages."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from src.orchestrator.classify import run_classify
from src.orchestrator.investigate import run_investigate
from src.orchestrator.models import ask, get_model
from src.orchestrator.page_steps import plan_problem
from src.orchestrator.prompt_registry import load_prompt, stamp_prompt_metadata
from src.orchestrator.repo_agent import load_feature_map
from src.orchestrator.schemas import BugIntent, BugReportInput, StageName
from src.orchestrator.stage1_intent import run_stage1
from src.orchestrator.stage2_prompts import build_page_plan_messages
from src.orchestrator.stage2_schemas import DiagnosticReport, PagePlan, ProofMatch, TriageTag, WayResult
from src.orchestrator.state import create_initial_state
from src.sandbox.results import ReproOutcome, ReproProof

REPO_ROOT = Path(__file__).resolve().parent.parent


def run_check_target(
    prompt_id: str,
    inputs: dict[str, Any],
    *,
    prompt_version: str | None = None,
    model: Any = None,
    repo_root_base: Path = REPO_ROOT,
) -> dict[str, Any]:
    """Execute the stage target corresponding to `prompt_id` and return JSON-serializable output."""
    if prompt_id == "extract_bug_intent":
        state = create_initial_state(
            BugReportInput(text=inputs["text"], image_path=inputs.get("image_path"))
        )
        result = run_stage1(state, model=model, prompt_version=prompt_version)
        return result.model_dump(mode="json")

    state = create_initial_state(BugReportInput(text=inputs.get("report") or inputs["intent"]["actual_behavior"]))
    intent = BugIntent.model_validate(inputs["intent"])
    state["intent"] = intent

    if prompt_id == "plan_page_steps":
        feature_map = load_feature_map((repo_root_base / inputs["repo_path"]).resolve())
        prompt = load_prompt(prompt_id, version=prompt_version)
        stamp_prompt_metadata(prompt)
        plan = ask(
            model or get_model(StageName.REPRODUCE),
            PagePlan,
            build_page_plan_messages(prompt.body, state["report"].text, intent, feature_map),
        )
        if plan is None:
            raise RuntimeError("Reproduce stage returned no structured PagePlan.")
        problem = plan_problem(plan, feature_map) if plan.ways_in else None
        return {"plan": plan.model_dump(mode="json"), "problem": problem}

    if prompt_id == "classify_bug_diagnosis":
        proof = ReproProof.model_validate(inputs["proof"])
        lines = [line.strip() for line in inputs["script"].splitlines()]
        body = [line for line in lines[lines.index(next(x for x in lines if x.startswith("def repro"))) + 1 :] if line]
        failed = body.index(proof.failing_statement) if proof.failing_statement in body else len(body) - 1
        way = WayResult(label="test", steps=body, failed_step=failed, script=inputs["script"], proof=proof)
        return run_classify(
            state, [way], inputs.get("feature_map", ""), model=model, prompt_version=prompt_version
        ).model_dump(mode="json")

    if prompt_id == "investigate_codebase":
        repo_root = (repo_root_base / inputs["repo_path"]).resolve()
        proof = ReproProof(
            outcome=ReproOutcome.ASSERTION_FAILED, exit_code=1, error=inputs["error"],
            repro_script_path="repro.py", artifacts_dir="artifacts",
            network_errors=inputs["network_errors"], page_evidence=inputs["page_evidence"],
        )
        way = WayResult(label="page", steps=inputs["steps"], failed_step=len(inputs["steps"]) - 1, script="", proof=proof)
        diagnosis = DiagnosticReport(
            proof_match=ProofMatch.SAME_FAILURE, triage_tag=TriageTag.OTHER, confidence=1.0,
            evidence_summary=inputs["evidence_summary"],
        )
        cause = run_investigate(
            state, repo_root, way, diagnosis, [way.describe()], load_feature_map(repo_root),
            model=model, prompt_version=prompt_version,
        )
        return cause.model_dump(mode="json")

    raise ValueError(
        f"Unsupported prompt_id {prompt_id!r}; expected one of: "
        "extract_bug_intent, plan_page_steps, classify_bug_diagnosis, investigate_codebase"
    )
