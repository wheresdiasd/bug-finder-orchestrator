"""What the bug finder hands back when a run ends: one `FinishedRun`, written as one JSON line.

The recorder, outside this container, reads that line and saves it. It trusts nothing in it, so this
module only describes the run. Where it is saved, and for whom, is decided in `src/records`.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from datetime import datetime
from typing import Annotated, Literal

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, field_serializer
from pydantic_core import to_jsonable_python

from src.orchestrator.gates import ReadingResult, RunResult
from src.orchestrator.redaction import hide_secrets
from src.orchestrator.schemas import StageName
from src.orchestrator.stage2_schemas import Attempt
from src.sandbox.runner_service import RUN_ID_RE

# The same run ID the runner accepts, matched whole.
RUN_ID_PATTERN = f"^{RUN_ID_RE.pattern}$"
# Postgres refuses a NUL character and text that is not valid UTF-8, such as a lone surrogate.
_UNSTORABLE = re.compile(r"[\x00\ud800-\udfff]")
# A provider may name a model with a `models/` prefix or a release date that the configured name leaves out.
_PROVIDER_PREFIX = re.compile(r"^models/")
_RELEASE_DATE = re.compile(r"-\d{8}$")


def utc_time(text: str) -> str:
    """Accept an ISO 8601 time only when it says its UTC offset, so every saved time means one moment."""
    if datetime.fromisoformat(text).utcoffset() is None:
        raise ValueError("a time must say its UTC offset")
    return text


UtcTime = Annotated[str, AfterValidator(utc_time)]


class _Frozen(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class StepUse(_Frozen):
    """The model and prompt that one step of the run was set to use, in the order the steps started."""

    sequence: int = Field(ge=1)
    step: StageName
    model: str
    prompt_version: str
    prompt_hash: str


class ModelTokens(_Frozen):
    """What one model used in the whole run. Each count is separate, so a price applies to each one."""

    input_not_cached: int = Field(ge=0)
    input_cached: int = Field(ge=0)
    cache_write: int = Field(ge=0)
    output: int = Field(ge=0)


def _fields_only(model: BaseModel) -> dict[str, object]:
    """Write a gate result as the fields it was built from.

    A gate result calculates its decisions and refuses them as input, and `RunResult` leaves out the
    browser results it decides from. Written this way, the reader rebuilds the same result.
    """
    return {name: to_jsonable_python(getattr(model, name)) for name in type(model).model_fields}


class _EndingBase(_Frozen):
    @field_serializer("reading", check_fields=False)
    def _write_reading(self, reading: ReadingResult | None) -> dict[str, object] | None:
        return None if reading is None else _fields_only(reading)


class StoppedAfterReading(_EndingBase):
    """The run stopped after the report was read: it is not a bug report, or there is no website to test."""

    kind: Literal["stopped_after_reading"] = "stopped_after_reading"
    reading: ReadingResult


class Tested(_EndingBase):
    """The website was tried. The result may still hold a stage that failed after some evidence."""

    kind: Literal["tested"] = "tested"
    reading: ReadingResult
    result: RunResult

    @field_serializer("result")
    def _write_result(self, result: RunResult) -> dict[str, object]:
        return _fields_only(result)


class Crashed(_EndingBase):
    """A stage raised an error that the pipeline did not catch. What finished before it is kept."""

    kind: Literal["crashed"] = "crashed"
    stage: StageName | None
    error_type: str
    error: str
    reading: ReadingResult | None = None


Ending = Annotated[StoppedAfterReading | Tested | Crashed, Field(discriminator="kind")]


class FinishedRun(_Frozen):
    """Everything the bug finder knows about one run when it ends."""

    run_id: str = Field(pattern=RUN_ID_PATTERN)
    ended_at: UtcTime
    ending: Ending
    attempts: list[Attempt]
    steps: list[StepUse]
    tokens: dict[str, ModelTokens]
    feature_map: str | None = None
    bug_finder_commit: str


def _count(details: Mapping[str, object], name: str) -> int:
    value = details.get(name)
    return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else 0


def _tokens(usage: Mapping[str, object]) -> ModelTokens:
    """Split one model's usage. Providers leave out what they don't have: Gemini sends no cache writes."""
    details = usage.get("input_token_details")
    found: Mapping[str, object] = details if isinstance(details, Mapping) else {}
    cached = _count(found, "cache_read")
    # LangChain sets cache_creation to 0 when it gives the two cache lifetimes instead, so the sum counts each once.
    written = sum(_count(found, name) for name in ("cache_creation", "ephemeral_5m_input_tokens", "ephemeral_1h_input_tokens"))
    # input_tokens already holds the cached and written tokens.
    not_cached = max(0, _count(usage, "input_tokens") - cached - written)
    return ModelTokens(input_not_cached=not_cached, input_cached=cached, cache_write=written, output=_count(usage, "output_tokens"))


def _model_name(key: str, steps: list[StepUse]) -> str:
    """Name a model as the steps do (`provider:model`), when exactly one step model has that ID.

    Providers report the bare model ID, sometimes as `models/<id>` or with a release date such as
    `-20250514` at the end. The exact ID is tried first; the key is kept as it is when nothing, or
    more than one model, matches.
    """
    matches = {step.model for step in steps if step.model == key or step.model.split(":", 1)[-1] == key}
    if len(matches) == 1:
        return matches.pop()
    if matches:
        return key
    bare = _RELEASE_DATE.sub("", _PROVIDER_PREFIX.sub("", key))
    loose = {step.model for step in steps if step.model.split(":", 1)[-1] == bare}
    return loose.pop() if len(loose) == 1 else key


def extract_tokens(usage_metadata: Mapping[str, Mapping[str, object]], steps: list[StepUse]) -> dict[str, ModelTokens]:
    """Return the tokens of each model, named as in `steps` when exactly one step model has that ID."""
    totals: dict[str, ModelTokens] = {}
    for key, usage in usage_metadata.items():
        name, counted = _model_name(key, steps), _tokens(usage)
        if (before := totals.get(name)) is not None:
            counted = ModelTokens(
                input_not_cached=before.input_not_cached + counted.input_not_cached,
                input_cached=before.input_cached + counted.input_cached,
                cache_write=before.cache_write + counted.cache_write,
                output=before.output + counted.output,
            )
        totals[name] = counted
    return totals


class Stage1Output(BaseModel):
    """CLI pipeline result when execution stops after Stage 1."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    stage1: ReadingResult


class Stage2Output(BaseModel):
    """CLI pipeline result when both Stage 1 and Stage 2 run."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    run_id: str
    stage1: ReadingResult
    stage2: RunResult


PipelineOutput = Stage1Output | Stage2Output


def format_cli_output(output: PipelineOutput) -> str:
    """Format a typed pipeline result as the exact JSON printed on stdout."""
    match output:
        case Stage1Output(stage1=stage1):
            return json.dumps(stage1.model_dump(mode="json"), indent=2, ensure_ascii=False)
        case Stage2Output(run_id=run_id, stage1=stage1, stage2=stage2):
            return json.dumps(
                {
                    "run_id": run_id,
                    "stage1": stage1.model_dump(mode="json"),
                    "stage2": stage2.model_dump(mode="json"),
                },
                indent=2,
            )


def storable(value: object) -> object:
    """Return a copy of a JSON-ready value with NUL and lone surrogates replaced by U+FFFD, in text and dict keys.

    `str.encode("utf-8", "replace")` is not enough: it turns a surrogate into `?` and keeps NUL.
    """
    if isinstance(value, str):
        return _UNSTORABLE.sub("\ufffd", value)
    if isinstance(value, dict):
        return {storable(name): storable(item) for name, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [storable(item) for item in value]
    return value


def unstorable_text(value: object, where: str = "$") -> list[str]:
    """Return where a JSON-ready value holds text that `storable` would have replaced."""
    if isinstance(value, str):
        return [where] if _UNSTORABLE.search(value) else []
    if isinstance(value, dict):
        return [p for name, item in value.items() for p in unstorable_text(name, where) + unstorable_text(item, f"{where}.{name}")]
    if isinstance(value, list):
        return [p for index, item in enumerate(value) for p in unstorable_text(item, f"{where}[{index}]")]
    return []


def finished_run_line(finished: FinishedRun) -> bytes:
    """Write a FinishedRun as one line of JSON, with keys hidden and only text that Postgres can store."""
    data = storable(hide_secrets(finished.model_dump(mode="json")))
    return json.dumps(data, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf-8") + b"\n"
