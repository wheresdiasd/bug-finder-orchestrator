"""Structured failure reflection helper for the Stage 2 reproduction retry loop."""

from __future__ import annotations

from typing import Any

from src.orchestrator.models import structured_output
from src.orchestrator.prompt_registry import load_prompt, stamp_prompt_metadata
from src.orchestrator.schemas import BugIntent
from src.orchestrator.stage2_prompts import build_reflect_failure_messages
from src.orchestrator.stage2_schemas import AttemptReflection, InvestigationSummary, RetryAttemptRecord
from src.sandbox.results import ReproOutcome, ReproProof

PROMPT_ID = "reflect_repro_failure"


def should_reflect_with_llm(proof: ReproProof, *, is_static_ast_error: bool) -> bool:
    """Skip LLM reflection on static AST rejections; reflect on runtime script errors."""
    if is_static_ast_error:
        return False
    return proof.outcome == ReproOutcome.SCRIPT_ERROR


def reflect_repro_failure(
    intent: BugIntent,
    investigation: InvestigationSummary,
    proof: ReproProof,
    script_code: str,
    *,
    model: Any,
    retry_history: list[RetryAttemptRecord | dict[str, Any]] | None = None,
    prompt_version: str | None = None,
) -> AttemptReflection:
    """Invoke the reflection prompt to diagnose why a reproduction attempt failed."""
    prompt = load_prompt(PROMPT_ID, version=prompt_version)
    stamp_prompt_metadata(prompt)
    messages = build_reflect_failure_messages(
        prompt.body,
        intent,
        investigation,
        proof,
        script_code,
        retry_history=retry_history,
    )
    reflection = structured_output(model, AttemptReflection).invoke(messages)
    if reflection is None:
        raise RuntimeError("Repro reflection returned no structured AttemptReflection.")
    return reflection
