"""Prompt and message builders for Stage 2 Steps A, B, and C."""

import json
from typing import Any

from langchain_core.messages import HumanMessage, SystemMessage

from src.orchestrator.schemas import BugIntent
from src.orchestrator.stage2_schemas import InvestigationSummary

STEP_A_SYSTEM = (
    "You are Step A of a bug-finder pipeline: a read-only codebase investigator. "
    "Use ls, glob, grep, and read_file to locate the exact files, route, and UI selectors "
    "involved in the reported bug. Do not edit files or spawn subagents. Start from "
    "feature_map.md when provided; otherwise search the repo directly and stop once you "
    "find the relevant handlers and selectors."
)

STEP_B_SYSTEM = (
    "You are Step B of a bug-finder pipeline: generate a minimal declarative ReproPlan "
    "that tests the EXPECTED behavior so the test FAILS if the bug exists and PASSES if fixed. "
    "Use concrete CSS selectors observed in the codebase, start with a 'goto' step, "
    "and end with an assertion step ('assert_visible', 'assert_text', or 'assert_url_contains')."
)

STEP_C_SYSTEM = (
    "You are Step C of a bug-finder pipeline: classify the bug ONLY from the code investigation "
    "and Playwright runtime proof. Set reproduced=True only when the browser proof confirms the "
    "reported failure (e.g. outcome='assertion_failed' or matching console/network errors). "
    "Choose the best TriageTag: ui_functional, data_state, config_env, infra_dependency, "
    "unreproducible, or other, with calibrated confidence in [0.0, 1.0]."
)


def build_step_a_messages(intent: BugIntent, feature_map: str) -> list[SystemMessage | HumanMessage]:
    """Build initial messages for Step A read-only codebase search."""
    fm_block = feature_map if feature_map else "(No feature_map.md found — start with ls, glob, or grep.)"
    user_text = (
        f"BugIntent:\n{intent.model_dump_json(indent=2)}\n\n"
        f"feature_map.md:\n{fm_block}"
    )
    return [SystemMessage(content=STEP_A_SYSTEM), HumanMessage(content=user_text)]


def build_step_b_messages(
    intent: BugIntent,
    investigation: InvestigationSummary,
    prior_error: str | None = None,
) -> list[SystemMessage | HumanMessage]:
    """Build messages to generate or refine a declarative Playwright ReproPlan."""
    parts = [
        f"BugIntent:\n{intent.model_dump_json(indent=2)}",
        f"InvestigationSummary:\n{investigation.model_dump_json(indent=2)}",
    ]
    if prior_error:
        parts.append(
            "Previous repro attempt failed with a script/selector error (not an assertion failure). "
            f"Fix the selectors or steps:\n{prior_error}"
        )
    return [SystemMessage(content=STEP_B_SYSTEM), HumanMessage(content="\n\n".join(parts))]


def build_step_c_messages(
    intent: BugIntent,
    investigation: InvestigationSummary,
    proof: dict[str, Any],
) -> list[SystemMessage | HumanMessage]:
    """Build messages for Step C evidence-based classification."""
    user_text = (
        f"BugIntent:\n{intent.model_dump_json(indent=2)}\n\n"
        f"InvestigationSummary:\n{investigation.model_dump_json(indent=2)}\n\n"
        f"Playwright Proof:\n{json.dumps(proof, indent=2)}"
    )
    return [SystemMessage(content=STEP_C_SYSTEM), HumanMessage(content=user_text)]
