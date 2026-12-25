"""Step B executor: generate Playwright repro.py and run per-attempt Docker sandboxes."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any, Callable

from src.orchestrator.failure_sorting import normalize_error_signature, sort_attempt_failure
from src.orchestrator.models import structured_output
from src.orchestrator.prompt_registry import load_prompt
from src.orchestrator.repro_reflect import reflect_repro_failure, should_reflect_with_llm
from src.orchestrator.schemas import BugIntent
from src.orchestrator.stage2_prompts import build_repro_script_messages
from src.orchestrator.stage2_schemas import (
    AttemptReflection,
    InvestigationSummary,
    ReproScript,
    RetryAttemptRecord,
)
from src.sandbox.docker_runner import run_in_docker, save_rejected_script
from src.sandbox.results import ReproOutcome, ReproProof
from src.sandbox.script_validator import InvalidScriptError, ValidatedScript

_logger = logging.getLogger(__name__)
_BOUNDARY_BLOCK_NAMES = frozenset({"app_to_third_party", "app_to_environment"})


def _rejected_proof(attempt_dir: Path, code: str, reason: str, attempt: int) -> ReproProof:
    artifacts = attempt_dir / "artifacts"
    script_path = attempt_dir / "repro.py"
    error = f"Script validation failed: {reason}"
    save_rejected_script(attempt_dir, code, error)
    return ReproProof(
        outcome=ReproOutcome.SCRIPT_ERROR,
        exit_code=2,
        error=error,
        repro_script_path=str(script_path),
        artifacts_dir=str(artifacts),
        attempt=attempt,
    )


def _strip_code_fences(code: str) -> str:
    text = code.strip()
    if text.startswith("```"):
        lines = text.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]
        text = "\n".join(lines).strip()
    return text + "\n"


def execute_repro_with_retries(
    intent: BugIntent,
    investigation: InvestigationSummary,
    target_url: str,
    artifacts_dir: str | Path,
    llm: Any,
    max_retries: int = 2,
    runner_fn: Callable[..., ReproProof] = run_in_docker,
    system_prompt: str | None = None,
    reflect_model: Any = None,
    fallback_model: Any = None,
    fallback_model_name: str = "",
    primary_model_name: str = "",
    on_history: Callable[[list[RetryAttemptRecord]], None] | None = None,
    reflect_prompt_version: str | None = None,
) -> ReproProof:
    """Generate repro.py into attempt_N/, run inside Docker, and retry only script_error."""
    base_dir = Path(artifacts_dir)
    prompt_body = system_prompt or load_prompt("generate_repro_script").body
    prior_error: str | None = None
    last_reflection: AttemptReflection | None = None
    history: list[RetryAttemptRecord] = []
    proof: ReproProof | None = None
    used_fallback = False
    use_fallback_next = False

    for attempt in range(1, max_retries + 2):
        if use_fallback_next and fallback_model is not None and not used_fallback:
            active_model = fallback_model
            active_model_name = fallback_model_name or "fallback"
            used_fallback = True
            use_fallback_next = False
        else:
            active_model = llm
            active_model_name = primary_model_name

        script = structured_output(active_model, ReproScript).invoke(
            build_repro_script_messages(
                prompt_body,
                intent,
                investigation,
                prior_error=prior_error,
                retry_history=history or None,
                reflection=last_reflection,
            )
        )
        if script is None:
            raise RuntimeError("Reproduce stage returned no structured ReproScript.")

        attempt_dir = base_dir / f"attempt_{attempt}"
        cleaned_code = _strip_code_fences(script.code)
        is_ast_error = False
        try:
            validated = ValidatedScript(cleaned_code)
        except InvalidScriptError as exc:
            is_ast_error = True
            proof = _rejected_proof(attempt_dir, cleaned_code, str(exc), attempt)
        else:
            proof = runner_fn(target_url, attempt_dir, validated)
            proof = proof.model_copy(update={"attempt": attempt})

        proof = sort_attempt_failure(proof, cleaned_code, target_url, investigation)
        sig = normalize_error_signature(proof.error)
        history.append(
            RetryAttemptRecord(
                attempt=attempt,
                model_used=active_model_name,
                script_summary=script.summary,
                script_code=cleaned_code,
                outcome=proof.outcome,
                exit_code=proof.exit_code,
                error=proof.error,
                error_signature=sig,
                page_evidence=proof.page_evidence,
            )
        )
        if on_history is not None:
            on_history(history)

        if proof.outcome != ReproOutcome.SCRIPT_ERROR:
            return proof
        if attempt >= max_retries + 1:
            return proof
        if sig and sum(1 for rec in history if rec.error_signature == sig) >= 2:
            return proof

        last_reflection = None
        if should_reflect_with_llm(proof, is_static_ast_error=is_ast_error):
            try:
                last_reflection = reflect_repro_failure(
                    intent,
                    investigation,
                    proof,
                    cleaned_code,
                    model=reflect_model or llm,
                    retry_history=history[:-1] or None,
                    prompt_version=reflect_prompt_version,
                )
            except Exception as exc:
                # Reflection only improves the next attempt, so its failure must not end the run.
                _logger.warning("Reflection failed (%s); retrying without it.", type(exc).__name__)

        if last_reflection is not None:
            history[-1] = history[-1].model_copy(update={"reflection": last_reflection})
            if on_history is not None:
                on_history(history)

            if last_reflection.is_boundary_block and last_reflection.stopped_at_boundary in _BOUNDARY_BLOCK_NAMES:
                promoted = sort_attempt_failure(
                    proof, cleaned_code, target_url, investigation, reflection=last_reflection
                )
                if promoted.outcome == ReproOutcome.BOUNDARY_BLOCKED:
                    proof = promoted
                    history[-1] = history[-1].model_copy(
                        update={
                            "outcome": proof.outcome,
                            "exit_code": proof.exit_code,
                            "error": proof.error,
                        }
                    )
                    if on_history is not None:
                        on_history(history)
                    return proof

        if not is_ast_error and fallback_model is not None and not used_fallback:
            use_fallback_next = True
        prior_error = proof.error or "Unknown Playwright script error"

    assert proof is not None
    return proof
