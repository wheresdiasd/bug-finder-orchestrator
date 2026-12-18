"""Message builders for Stage 2 investigate, reproduce, and classify."""

from langchain_core.messages import HumanMessage, SystemMessage

from src.orchestrator.schemas import BugIntent
from src.orchestrator.stage2_schemas import InvestigationSummary, ReproProof

INVESTIGATE_SUMMARIZE_INSTRUCTION = (
    "Summarize your verified codebase findings as InvestigationSummary."
)


def build_investigate_user_message(intent: BugIntent, feature_map: str) -> HumanMessage:
    """Build the initial HumanMessage for the read-only investigation agent."""
    fm_block = feature_map if feature_map else "(No feature_map.md found; start with ls, glob, or grep.)"
    user_text = (
        f"BugIntent:\n{intent.model_dump_json(indent=2)}\n\n"
        f"feature_map.md:\n{fm_block}"
    )
    return HumanMessage(content=user_text)


def build_repro_script_messages(
    system_prompt: str,
    intent: BugIntent,
    investigation: InvestigationSummary,
    prior_error: str | None = None,
) -> list[SystemMessage | HumanMessage]:
    """Build messages to generate or refine Playwright repro.py source."""
    parts = [
        f"BugIntent:\n{intent.model_dump_json(indent=2)}",
        f"InvestigationSummary:\n{investigation.model_dump_json(indent=2)}",
    ]
    if prior_error:
        parts.append(
            "Previous repro.py attempt exited with script_error (not an assertion failure). "
            f"Fix the script error or locator:\n{prior_error}"
        )
    return [SystemMessage(content=system_prompt), HumanMessage(content="\n\n".join(parts))]


def build_classify_diagnosis_messages(
    system_prompt: str,
    intent: BugIntent,
    investigation: InvestigationSummary,
    proof: ReproProof,
) -> list[SystemMessage | HumanMessage]:
    """Build messages for evidence-based triage classification."""
    user_text = (
        f"BugIntent:\n{intent.model_dump_json(indent=2)}\n\n"
        f"InvestigationSummary:\n{investigation.model_dump_json(indent=2)}\n\n"
        f"ReproProof:\n{proof.model_dump_json(indent=2)}"
    )
    return [SystemMessage(content=system_prompt), HumanMessage(content=user_text)]
