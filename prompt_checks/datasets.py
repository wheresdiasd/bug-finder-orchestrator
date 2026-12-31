"""Saved check cases: the prompt names, what a case of each prompt holds, the loader, and the LangSmith sync.

A case is stored and sent to LangSmith as plain JSON. `read_inputs` and `read_expected` turn that JSON into
the typed form of its prompt. The loader, the targets and the checks all go through these two functions,
so a prompt's name is paired with its types here and nowhere else.
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Annotated, Literal, Never, NoReturn, get_args

from pydantic import BaseModel, Field, StrictBool, TypeAdapter, ValidationError, field_validator

from src.orchestrator.schemas import ReportSummary, RunStatus
from src.orchestrator.stage2_schemas import TriageTag
from src.sandbox.results import BrowserRecord, JsonObject, PageEvidence

if TYPE_CHECKING:
    from langsmith import Client
    from langsmith.schemas import Example

DATASETS_DIR = Path(__file__).resolve().parent / "datasets"
PromptId = Literal["extract_bug_intent", "plan_page_steps", "classify_bug_diagnosis", "investigate_codebase"]
SUPPORTED_PROMPTS: tuple[PromptId, ...] = get_args(PromptId)


def _unsupported(name: str) -> ValueError:
    return ValueError(f"Unsupported prompt_id {name!r}; expected one of: {', '.join(SUPPORTED_PROMPTS)}")


def known_prompt(name: str) -> PromptId:
    """Return a name from outside, such as the command line, as a prompt name. Raise ValueError for any other."""
    for prompt_id in SUPPORTED_PROMPTS:
        if name == prompt_id:
            return prompt_id
    raise _unsupported(name)


def unsupported(prompt_id: Never) -> NoReturn:
    """End a `match` over the prompt names. mypy refuses this call while a listed name has no branch."""
    raise _unsupported(prompt_id)


class IntentInputs(BaseModel):
    """What an extract_bug_intent case gives Stage 1."""

    text: str
    image_path: str | None = None


class _AfterStage1(BaseModel):
    """What every later stage needs: the Stage 1 answer, and the report when the case has one."""

    summary: ReportSummary
    report: str | None = None

    @property
    def report_text(self) -> str:
        """Return the report, or what the user saw when the case has no report."""
        return self.report or self.summary.actual_behavior


class PlanInputs(_AfterStage1):
    """What a plan_page_steps case gives the planner."""

    repo_path: str


class DiagnosisInputs(_AfterStage1):
    """What a classify_bug_diagnosis case gives the judge: one browser result and the script behind it."""

    record: BrowserRecord
    script: str
    feature_map: str = ""


class CodeInputs(_AfterStage1):
    """What an investigate_codebase case gives the code search: a failed step and its evidence."""

    repo_path: str
    steps: list[str]
    error: str
    network_errors: list[JsonObject]
    page_evidence: PageEvidence
    evidence_summary: str


CaseInputs = IntentInputs | PlanInputs | DiagnosisInputs | CodeInputs


# In every expectation below, a field without a default is always scored. A field left out of a case
# adds no score, so a misspelt name must not pass as "left out": load_dataset refuses unknown names.
class _ExpectedAnswer(BaseModel):
    """Refuses a field that is given as null, so that null can't switch a score off without a word."""

    @field_validator("*", mode="before")
    @classmethod
    def _null_is_not_left_out(cls, value: object) -> object:
        if value is None:
            raise ValueError("leave the name out instead of giving null")
        return value


class IntentExpected(_ExpectedAnswer):
    """The right Stage 1 answer for a case."""

    is_bug_report: StrictBool
    expected_status: RunStatus
    expect_missing_info: StrictBool | None = None
    require_possible_failure: StrictBool = False
    failing_step_known: StrictBool | None = None
    expected_page_keywords: list[str] = Field(default_factory=list)


class PlanExpected(BaseModel):
    """A plan is wanted: the names it must use, and the names it must check."""

    expect_plan: Literal[True]
    must_use: list[str]
    must_check: list[str] = Field(default_factory=list)


class NoPlanExpected(BaseModel):
    """No plan is wanted: the planner must say that it cannot test the report."""

    expect_plan: Literal[False]


class DiagnosisExpected(_ExpectedAnswer):
    """The right opinion on a failed step."""

    problem_seen: StrictBool
    allowed_tags: list[TriageTag] | None = None
    matches_report: StrictBool | None = None
    min_confidence: float | None = None


class CodeExpected(BaseModel):
    """The file that holds the mistake."""

    first_file: str


Expected = IntentExpected | PlanExpected | NoPlanExpected | DiagnosisExpected | CodeExpected
_PLAN_EXPECTED: TypeAdapter[PlanExpected | NoPlanExpected] = TypeAdapter(
    Annotated[PlanExpected | NoPlanExpected, Field(discriminator="expect_plan")]
)


def _extra(known_names_only: bool) -> Literal["forbid"] | None:
    return "forbid" if known_names_only else None


def read_inputs(prompt_id: PromptId, inputs: Mapping[str, object], *, known_names_only: bool = False) -> CaseInputs:
    """Return a case's inputs in the type of its prompt. Raise ValidationError when they do not fit.

    With known_names_only, a name that no model has is refused at any depth, also inside `summary` and `record`.
    """
    extra = _extra(known_names_only)
    match prompt_id:
        case "extract_bug_intent":
            return IntentInputs.model_validate(inputs, extra=extra)
        case "plan_page_steps":
            return PlanInputs.model_validate(inputs, extra=extra)
        case "classify_bug_diagnosis":
            return DiagnosisInputs.model_validate(inputs, extra=extra)
        case "investigate_codebase":
            return CodeInputs.model_validate(inputs, extra=extra)
        case _:
            unsupported(prompt_id)


def read_expected(prompt_id: PromptId, expected: Mapping[str, object], *, known_names_only: bool = False) -> Expected:
    """Return a case's expected answer in the type of its prompt. Raise ValidationError when it does not fit."""
    extra = _extra(known_names_only)
    match prompt_id:
        case "extract_bug_intent":
            return IntentExpected.model_validate(expected, extra=extra)
        case "plan_page_steps":
            return _PLAN_EXPECTED.validate_python(expected, extra=extra)
        case "classify_bug_diagnosis":
            return DiagnosisExpected.model_validate(expected, extra=extra)
        case "investigate_codebase":
            return CodeExpected.model_validate(expected, extra=extra)
        case _:
            unsupported(prompt_id)


class CheckCase(BaseModel):
    """One saved case, as stored in a prompt's JSONL file and as sent to LangSmith.

    `inputs` and `expected` stay plain JSON so that the rows in LangSmith do not change.
    Read them with `read_inputs` and `read_expected`.
    """

    id: str
    inputs: JsonObject
    expected: JsonObject
    tags: list[str] = Field(default_factory=list)


def load_dataset(
    prompt_id: PromptId,
    datasets_dir: Path = DATASETS_DIR,
    limit: int | None = None,
) -> list[CheckCase]:
    """Load the cases in `<datasets_dir>/<prompt_id>.jsonl`.

    Every case in the file must fit its prompt, with no unknown name, or nothing is loaded.
    """
    known_prompt(prompt_id)
    path = Path(datasets_dir) / f"{prompt_id}.jsonl"
    cases = [
        CheckCase.model_validate_json(line, extra="forbid")
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    for case in cases:
        try:
            read_inputs(prompt_id, case.inputs, known_names_only=True)
            read_expected(prompt_id, case.expected, known_names_only=True)
        except ValidationError as exc:
            raise ValueError(f"{path.name}: case {case.id!r} does not fit {prompt_id}: {exc}") from exc
    return cases[:limit] if limit is not None else cases


def sync_langsmith_dataset(prompt_id: PromptId, cases: list[CheckCase], client: Client) -> str:
    """Create or upsert synthetic contract-check cases into a LangSmith dataset and return its name."""
    dataset_name = f"bug-finder-checks-{prompt_id}"
    if not client.has_dataset(dataset_name=dataset_name):
        client.create_dataset(
            dataset_name=dataset_name,
            description=f"Synthetic deterministic contract check cases for prompt '{prompt_id}'.",
        )

    existing: dict[str, Example] = {}
    for ex in list(client.list_examples(dataset_name=dataset_name)):
        case_id = (ex.metadata or {}).get("case_id")
        # Our case ids are text, so an example with any other id is never looked up.
        if isinstance(case_id, str):
            existing[case_id] = ex

    for case in cases:
        metadata = {"case_id": case.id, "tags": case.tags}
        if case.id not in existing:
            client.create_example(
                inputs=case.inputs,
                outputs=case.expected,
                metadata=metadata,
                dataset_name=dataset_name,
            )
            continue

        ex = existing[case.id]
        if ex.inputs != case.inputs or (ex.outputs or {}) != case.expected:
            client.update_example(
                ex.id,
                inputs=case.inputs,
                outputs=case.expected,
                metadata=metadata,
            )

    return dataset_name
