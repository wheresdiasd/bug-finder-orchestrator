"""The record of one run, as the recorder saves it."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Literal, get_args

from pydantic import AfterValidator, BaseModel, ConfigDict, Field

from src.orchestrator.finished_run import RUN_ID_PATTERN, Crashed, FinishedRun, StoppedAfterReading, Tested
from src.orchestrator.gates import RunResult, StopReason
from src.orchestrator.schemas import RunStatus
from src.orchestrator.stage2_schemas import StageFailure

# A customer or application name: lowercase, so it is safe in a file name, a URL and a database key.
SLUG_PATTERN = r"^[a-z0-9][a-z0-9_-]{0,62}$"
# A git commit, as `git rev-parse --short=12` or in full.
COMMIT_PATTERN = r"^[0-9a-f]{7,64}$"
# The evidence files of an attempt that are worth keeping. The others are small and already in the FinishedRun.
ArtifactName = Literal["trace.zip", "failure.png", "page_evidence.json"]
ARTIFACT_NAMES: tuple[ArtifactName, ...] = get_args(ArtifactName)

NoAnswerReason = Literal[
    "empty_output",
    "output_too_large",
    "not_one_line",
    "not_utf8",
    "not_json",
    "not_an_object",
    "unstorable_text",
    "wrong_shape",
    "wrong_run_id",
]
EndingKind = Literal["stopped_after_reading", "tested", "crashed", "no_answer"]


def _utc_time(text: str) -> str:
    if datetime.fromisoformat(text).utcoffset() is None:
        raise ValueError("a time must say its UTC offset")
    return text


class _Frozen(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Place(_Frozen):
    """Who the run was for, and which version of which application it tested."""

    customer: str = Field(pattern=SLUG_PATTERN)
    application: str = Field(pattern=SLUG_PATTERN)
    app_commit: str = Field(pattern=COMMIT_PATTERN)


class FileRef(_Frozen):
    """One evidence file of the run. The path is relative to the runs folder, so it means the same on any server."""

    attempt: int = Field(ge=1)
    name: ArtifactName
    path: str
    size: int = Field(ge=0)
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")


class NoAnswer(_Frozen):
    """The bug finder ended without a FinishedRun the recorder could read. Only the recorder makes one."""

    kind: Literal["no_answer"] = "no_answer"
    reason: NoAnswerReason
    exit_code: int | None = None


class RunRecord(_Frozen):
    """Everything saved about one run."""

    record_version: Literal[1] = 1
    run_id: str = Field(pattern=RUN_ID_PATTERN)
    place: Place
    report: str
    started_at: Annotated[str, AfterValidator(_utc_time)]
    finished: FinishedRun | NoAnswer
    files: list[FileRef]


def outcome_for_db(record: RunRecord) -> tuple[RunStatus, StopReason | None, EndingKind]:
    """Return the status, the reason to stop and how the run ended. mypy reports a missing return for a new ending."""
    match record.finished:
        case NoAnswer():
            return RunStatus.FAILED, None, "no_answer"
        case FinishedRun(ending=ending):
            match ending:
                case StoppedAfterReading(reading=reading):
                    return reading.status, None, "stopped_after_reading"
                case Tested(result=result):
                    return result.status, result.stop_reason, "tested"
                case Crashed(stage=stage, error_type=error_type, error=error):
                    if stage is None:
                        return RunStatus.FAILED, None, "crashed"
                    # The gate names the reason, so a crash and a caught failure in one stage stop for the same one.
                    failed = RunResult(stage_error=StageFailure(stage=stage, error_type=error_type, error=error))
                    return RunStatus.FAILED, failed.stop_reason, "crashed"
