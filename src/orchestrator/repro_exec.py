"""Step B executor: generate Playwright repro.py and run per-attempt Docker sandboxes."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Callable

from src.orchestrator.prompt_registry import load_prompt
from src.orchestrator.schemas import BugIntent
from src.orchestrator.stage2_prompts import build_repro_script_messages
from src.orchestrator.stage2_schemas import (
    InvestigationSummary,
    ReproOutcome,
    ReproProof,
    ReproScript,
)
from src.sandbox.docker_runner import run_in_docker
from src.sandbox.script_validator import validate_repro_script


def _rejected_proof(attempt_dir: Path, code: str, reason: str, attempt: int) -> ReproProof:
    artifacts = attempt_dir / "artifacts"
    artifacts.mkdir(parents=True, exist_ok=True)
    script_path = attempt_dir / "repro.py"
    script_path.write_text(code, encoding="utf-8")
    error = f"Script validation failed: {reason}"
    (artifacts / "error.txt").write_text(error, encoding="utf-8")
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
) -> ReproProof:
    """Generate repro.py into attempt_N/, run inside Docker, and retry only script_error."""
    base_dir = Path(artifacts_dir)
    prompt_body = system_prompt or load_prompt("generate_repro_script").body
    prior_error: str | None = None
    proof: ReproProof | None = None

    for attempt in range(1, max_retries + 2):
        script = llm.with_structured_output(ReproScript).invoke(
            build_repro_script_messages(prompt_body, intent, investigation, prior_error=prior_error)
        )
        if script is None:
            raise RuntimeError("Reproduce stage returned no structured ReproScript.")

        attempt_dir = base_dir / f"attempt_{attempt}"
        cleaned_code = _strip_code_fences(script.code)
        validation_error = validate_repro_script(cleaned_code)
        if validation_error:
            proof = _rejected_proof(attempt_dir, cleaned_code, validation_error, attempt)
        else:
            proof = runner_fn(target_url, attempt_dir, cleaned_code)
            proof = proof.model_copy(update={"attempt": attempt})
        if proof.outcome != ReproOutcome.SCRIPT_ERROR:
            return proof
        prior_error = proof.error or "Unknown Playwright script error"

    assert proof is not None
    return proof
