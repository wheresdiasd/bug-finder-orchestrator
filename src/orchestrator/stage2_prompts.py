"""Prompt and message builders for Stage 2 investigate, reproduce, and classify."""

from langchain_core.messages import HumanMessage, SystemMessage

from src.orchestrator.schemas import BugIntent
from src.orchestrator.stage2_schemas import InvestigationSummary, ReproProof

STEP_A_SYSTEM = (
    "You are a read-only codebase investigator. "
    "Use ls, glob, grep, and read_file to locate the exact files, route, and UI selectors "
    "involved in the reported bug. Do not edit files or spawn subagents. Start from "
    "feature_map.md when provided; otherwise search the repo directly. If no matching files, "
    "routes, or selectors exist in the repo, return findings=None and explain why in reason."
)

STEP_B_SYSTEM = (
    "You generate a self-contained Playwright Python module (repro.py) that defines "
    "`def repro(page, target_url: str) -> None:` using `from playwright.sync_api import expect` "
    "and `from urllib.parse import urljoin`. Test the EXPECTED behavior so an `expect(...)` "
    "assertion FAILS when the bug exists and PASSES when fixed. "
    "Use web-first `expect(...)` assertions and strict locators (`get_by_role`, `get_by_label`, "
    "`get_by_test_id`, or unique CSS selectors). Never use fixed sleeps (`wait_for_timeout` or "
    "`time.sleep`), never mask ambiguity with blind `.first`, and never swallow exceptions."
)

STEP_C_SYSTEM = (
    "You classify a bug ONLY from the codebase investigation and the typed ReproProof from Docker. "
    "Set reproduced=True ONLY when proof.outcome is 'assertion_failed'. If proof.outcome is "
    "'passed', 'script_error', or 'env_error', set reproduced=False. "
    "Choose the best TriageTag: ui_functional, data_state, config_env, infra_dependency, "
    "unreproducible, or other, with calibrated confidence in [0.0, 1.0]."
)


def build_investigate_user_message(intent: BugIntent, feature_map: str) -> HumanMessage:
    """Build the initial HumanMessage for the read-only investigation agent."""
    fm_block = feature_map if feature_map else "(No feature_map.md found; start with ls, glob, or grep.)"
    user_text = (
        f"BugIntent:\n{intent.model_dump_json(indent=2)}\n\n"
        f"feature_map.md:\n{fm_block}"
    )
    return HumanMessage(content=user_text)


def build_step_b_messages(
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
    return [SystemMessage(content=STEP_B_SYSTEM), HumanMessage(content="\n\n".join(parts))]


def build_step_c_messages(
    intent: BugIntent,
    investigation: InvestigationSummary,
    proof: ReproProof,
) -> list[SystemMessage | HumanMessage]:
    """Build messages for Step C evidence-based classification."""
    user_text = (
        f"BugIntent:\n{intent.model_dump_json(indent=2)}\n\n"
        f"InvestigationSummary:\n{investigation.model_dump_json(indent=2)}\n\n"
        f"ReproProof:\n{proof.model_dump_json(indent=2)}"
    )
    return [SystemMessage(content=STEP_C_SYSTEM), HumanMessage(content=user_text)]
