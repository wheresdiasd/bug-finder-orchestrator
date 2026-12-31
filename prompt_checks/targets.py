"""Stage execution targets adapting synthetic check inputs to orchestrator stages."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path

from langchain_core.language_models import BaseChatModel

from prompt_checks.checks import PlanAnswer
from prompt_checks.datasets import CodeInputs, DiagnosisInputs, IntentInputs, PlanInputs, PromptId, read_inputs
from src.orchestrator.classify import run_classify
from src.orchestrator.investigate import run_investigate
from src.orchestrator.models import ask, get_model
from src.orchestrator.page_steps import plan_problem
from src.orchestrator.prompt_registry import load_prompt, stamp_prompt_metadata
from src.orchestrator.repo_agent import load_feature_map
from src.orchestrator.schemas import BugReportInput, StageName
from src.orchestrator.stage1_intent import run_stage1
from src.orchestrator.stage2_prompts import build_check_plan_messages
from src.orchestrator.stage2_schemas import Attempt, FailureOpinion, CheckPlan, ProblemMatch, TriageTag
from src.orchestrator.state import create_initial_state
from src.sandbox.results import AttemptOutcome, BrowserRecord, JsonObject

REPO_ROOT = Path(__file__).resolve().parent.parent


def run_check_target(
    prompt_id: PromptId,
    inputs: Mapping[str, object],
    *,
    prompt_version: str | None = None,
    model: BaseChatModel | None = None,
    repo_root_base: Path = REPO_ROOT,
) -> JsonObject:
    """Run the stage that `prompt_id` names on a case's inputs, and return the stage's answer as JSON.

    Raises ValidationError when the inputs are not those of this prompt.
    """
    case = read_inputs(prompt_id, inputs)
    if isinstance(case, IntentInputs):
        state = create_initial_state(BugReportInput(text=case.text, image_path=case.image_path))
        return run_stage1(state, model=model, prompt_version=prompt_version).model_dump(mode="json")

    state = create_initial_state(BugReportInput(text=case.report_text))
    state["summary"] = case.summary
    match case:
        case PlanInputs():
            feature_map = load_feature_map((repo_root_base / case.repo_path).resolve())
            prompt = load_prompt(prompt_id, version=prompt_version)
            stamp_prompt_metadata(prompt)
            plan = ask(
                model or get_model(StageName.REPRODUCE),
                CheckPlan,
                build_check_plan_messages(prompt.body, state["report"].text, case.summary, feature_map),
                who="Reproduce stage",
            )
            problem = plan_problem(plan, feature_map) if plan.ways_in else None
            # The check reads this same type back, so the two cannot name the answer differently.
            return PlanAnswer(plan=plan, problem=problem).model_dump(mode="json")

        case DiagnosisInputs():
            lines = [line.strip() for line in case.script.splitlines()]
            body = [line for line in lines[lines.index(next(x for x in lines if x.startswith("def repro"))) + 1 :] if line]
            failing = case.record.failing_statement
            failed = body.index(failing) if failing in body else len(body) - 1
            way = Attempt(label="test", steps=body, failed_step=failed, script=case.script, record=case.record)
            return run_classify(
                state, [way], case.feature_map, model=model, prompt_version=prompt_version
            ).model_dump(mode="json")

        case CodeInputs():
            repo_root = (repo_root_base / case.repo_path).resolve()
            record = BrowserRecord(
                outcome=AttemptOutcome.ASSERTION_FAILED, exit_code=1, error=case.error,
                repro_script_path="repro.py", artifacts_dir="artifacts",
                network_errors=case.network_errors, page_evidence=case.page_evidence,
            )
            way = Attempt(label="page", steps=case.steps, failed_step=len(case.steps) - 1, script="", record=record)
            opinion = FailureOpinion(
                problem_match=ProblemMatch.SAME_PROBLEM, triage_tag=TriageTag.OTHER, confidence=1.0,
                evidence_summary=case.evidence_summary,
            )
            code = run_investigate(
                state, repo_root, way, opinion, [way.describe()], load_feature_map(repo_root),
                model=model, prompt_version=prompt_version,
            )
            return code.model_dump(mode="json")
