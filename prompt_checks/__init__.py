"""Deterministic contract and guardrail checks for versioned prompts.

These checks verify hard pipeline outcomes (Gate 1 routing, Gate 2A escalation
vs file/selector hits, AST safety of generated Playwright scripts, and Gate 2B
triage tags) against synthetic cases. They are NOT real-trace behavioral evals
or LLM-as-a-judge benchmarks.
"""

from prompt_checks.checks import (
    CheckResult,
    check_case,
    check_classify_bug_diagnosis,
    check_extract_bug_intent,
    check_generate_repro_script,
    check_investigate_codebase,
    make_langsmith_checkers,
)
from prompt_checks.datasets import (
    DATASETS_DIR,
    SUPPORTED_PROMPTS,
    CheckCase,
    load_dataset,
    sync_langsmith_dataset,
)
from prompt_checks.targets import REPO_ROOT, run_check_target

__all__ = [
    "CheckCase",
    "CheckResult",
    "DATASETS_DIR",
    "REPO_ROOT",
    "SUPPORTED_PROMPTS",
    "check_case",
    "check_classify_bug_diagnosis",
    "check_extract_bug_intent",
    "check_generate_repro_script",
    "check_investigate_codebase",
    "load_dataset",
    "make_langsmith_checkers",
    "run_check_target",
    "sync_langsmith_dataset",
]
