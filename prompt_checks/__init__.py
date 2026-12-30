"""Fixed checks on saved AI cases: reading a report, planning page steps, judging a failure, and finding code.

They compare a model's answer with an expected answer. They do not show how the whole tool does on a real site.
"""

from src.orchestrator.tracing import install_langsmith_redaction
from prompt_checks.checks import (
    CheckResult,
    check_case,
    check_classify_bug_diagnosis,
    check_extract_bug_intent,
    check_plan_page_steps,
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

install_langsmith_redaction()

__all__ = [
    "CheckCase",
    "CheckResult",
    "DATASETS_DIR",
    "REPO_ROOT",
    "SUPPORTED_PROMPTS",
    "check_case",
    "check_classify_bug_diagnosis",
    "check_extract_bug_intent",
    "check_plan_page_steps",
    "check_investigate_codebase",
    "load_dataset",
    "make_langsmith_checkers",
    "run_check_target",
    "sync_langsmith_dataset",
]
