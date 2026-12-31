"""Bug Finder Orchestrator package."""

from src.orchestrator.tracing import install_langsmith_redaction
from src.orchestrator.classify import run_classify
from src.orchestrator.event_logger import EventLogger
from src.orchestrator.gates import ReadingResult, RunResult
from src.orchestrator.investigate import run_investigate
from src.orchestrator.models import get_model, resolve_model_name
from src.orchestrator.reproduce import run_reproduce
from src.orchestrator.schemas import (
    BugIntent,
    BugReportInput,
    EventType,
    RunStatus,
    StageName,
)
from src.orchestrator.stage1_intent import run_stage1
from src.orchestrator.stage2_repro import run_stage2
from src.orchestrator.stage2_schemas import CodeCause, DiagnosticReport, PagePlan, StageFailure, TriageTag, Attempt
from src.orchestrator.state import SharedState, create_initial_state
from src.sandbox.results import AttemptOutcome, BrowserRecord

install_langsmith_redaction()

__all__ = [
    "BugIntent",
    "BugReportInput",
    "CodeCause",
    "DiagnosticReport",
    "EventLogger",
    "EventType",
    "PagePlan",
    "AttemptOutcome",
    "BrowserRecord",
    "RunStatus",
    "SharedState",
    "ReadingResult",
    "RunResult",
    "StageFailure",
    "StageName",
    "TriageTag",
    "Attempt",
    "create_initial_state",
    "get_model",
    "resolve_model_name",
    "run_classify",
    "run_investigate",
    "run_reproduce",
    "run_stage1",
    "run_stage2",
]
