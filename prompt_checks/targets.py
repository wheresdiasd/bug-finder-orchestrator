"""Stage execution targets adapting synthetic check inputs to orchestrator stages."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from src.orchestrator.classify import run_classify
from src.orchestrator.investigate import run_investigate
from src.orchestrator.models import get_model
from src.orchestrator.prompt_registry import load_prompt, stamp_prompt_metadata
from src.orchestrator.repro_exec import _strip_code_fences
from src.orchestrator.schemas import BugIntent, BugReportInput, StageName
from src.orchestrator.stage1_intent import run_stage1
from src.orchestrator.stage2_prompts import build_repro_script_messages
from src.orchestrator.stage2_schemas import InvestigationSummary, ReproScript
from src.orchestrator.state import create_initial_state
from src.sandbox.results import ReproProof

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

    if prompt_id == "classify_bug_diagnosis":
        state = create_initial_state(
            BugReportInput(text=inputs["intent"].get("actual_behavior", "check"))
        )
        state["intent"] = BugIntent.model_validate(inputs["intent"])
        state["scratchpad"]["investigation"] = InvestigationSummary.model_validate(
            inputs["investigation"]
        ).model_dump(mode="json")
        state["scratchpad"]["repro_proof"] = ReproProof.model_validate(
            inputs["proof"]
        ).model_dump(mode="json")
        state["scratchpad"]["repro_history"] = [{"script_code": inputs.get("script", "")}]
        result = run_classify(state, model=model, prompt_version=prompt_version)
        return result.model_dump(mode="json")

    if prompt_id == "generate_repro_script":
        prompt = load_prompt("generate_repro_script", version=prompt_version)
        stamp_prompt_metadata(prompt)
        messages = build_repro_script_messages(
            prompt.body,
            BugIntent.model_validate(inputs["intent"]),
            InvestigationSummary.model_validate(inputs["investigation"]),
            prior_error=inputs.get("prior_error"),
        )
        script = (model or get_model(StageName.REPRODUCE)).with_structured_output(
            ReproScript
        ).invoke(messages)
        if script is None:
            raise RuntimeError("Reproduce script generation returned no structured ReproScript.")
        cleaned_code = _strip_code_fences(script.code)
        return {"summary": script.summary, "code": cleaned_code}

    if prompt_id == "investigate_codebase":
        state = create_initial_state(
            BugReportInput(text=inputs["intent"].get("actual_behavior", "check"))
        )
        state["intent"] = BugIntent.model_validate(inputs["intent"])
        repo_root = (repo_root_base / inputs["repo_path"]).resolve()
        result = run_investigate(
            state,
            repo_root=repo_root,
            model=model,
            prompt_version=prompt_version,
        )
        return result.model_dump(mode="json")

    raise ValueError(
        f"Unsupported prompt_id {prompt_id!r}; expected one of: "
        "extract_bug_intent, investigate_codebase, generate_repro_script, classify_bug_diagnosis"
    )
