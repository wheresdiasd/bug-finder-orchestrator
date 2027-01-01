"""Bug Finder Orchestrator package.

Only the trace redaction is set up on import, so no trace can leave before keys are hidden. The
names below load on first use: the recorder imports `src.orchestrator.finished_run` and must not
pay for LangChain, LangGraph, DeepAgents or Google sign-in, which it never uses.
"""

from __future__ import annotations

import importlib
from typing import TYPE_CHECKING

from src.orchestrator.tracing import install_langsmith_redaction

install_langsmith_redaction()

if TYPE_CHECKING:
    from src.orchestrator.classify import run_classify
    from src.orchestrator.event_logger import EventLogger
    from src.orchestrator.gates import ReadingResult, RunResult
    from src.orchestrator.investigate import run_investigate
    from src.orchestrator.models import get_model, resolve_model_name
    from src.orchestrator.reproduce import run_reproduce
    from src.orchestrator.schemas import BugReportInput, EventType, ReportSummary, RunStatus, StageName
    from src.orchestrator.stage1_intent import run_stage1
    from src.orchestrator.stage2_repro import run_stage2
    from src.orchestrator.stage2_schemas import Attempt, CheckPlan, FailureOpinion, StageFailure, SuspectedCode, TriageTag
    from src.orchestrator.state import SharedState, create_initial_state
    from src.sandbox.results import AttemptOutcome, BrowserRecord

# Each exported name, and the module that holds it.
_HOMES: dict[str, str] = {
    "Attempt": "src.orchestrator.stage2_schemas",
    "AttemptOutcome": "src.sandbox.results",
    "BrowserRecord": "src.sandbox.results",
    "BugReportInput": "src.orchestrator.schemas",
    "CheckPlan": "src.orchestrator.stage2_schemas",
    "EventLogger": "src.orchestrator.event_logger",
    "EventType": "src.orchestrator.schemas",
    "FailureOpinion": "src.orchestrator.stage2_schemas",
    "ReadingResult": "src.orchestrator.gates",
    "ReportSummary": "src.orchestrator.schemas",
    "RunResult": "src.orchestrator.gates",
    "RunStatus": "src.orchestrator.schemas",
    "SharedState": "src.orchestrator.state",
    "StageFailure": "src.orchestrator.stage2_schemas",
    "StageName": "src.orchestrator.schemas",
    "SuspectedCode": "src.orchestrator.stage2_schemas",
    "TriageTag": "src.orchestrator.stage2_schemas",
    "create_initial_state": "src.orchestrator.state",
    "get_model": "src.orchestrator.models",
    "resolve_model_name": "src.orchestrator.models",
    "run_classify": "src.orchestrator.classify",
    "run_investigate": "src.orchestrator.investigate",
    "run_reproduce": "src.orchestrator.reproduce",
    "run_stage1": "src.orchestrator.stage1_intent",
    "run_stage2": "src.orchestrator.stage2_repro",
}


def __getattr__(name: str) -> object:
    """Load an exported name from its module the first time it is asked for (PEP 562)."""
    home = _HOMES.get(name)
    if home is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    value: object = getattr(importlib.import_module(home), name)
    globals()[name] = value
    return value


__all__ = [
    "Attempt",
    "AttemptOutcome",
    "BrowserRecord",
    "BugReportInput",
    "CheckPlan",
    "EventLogger",
    "EventType",
    "FailureOpinion",
    "ReadingResult",
    "ReportSummary",
    "RunResult",
    "RunStatus",
    "SharedState",
    "StageFailure",
    "StageName",
    "SuspectedCode",
    "TriageTag",
    "create_initial_state",
    "get_model",
    "resolve_model_name",
    "run_classify",
    "run_investigate",
    "run_reproduce",
    "run_stage1",
    "run_stage2",
]
