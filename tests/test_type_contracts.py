"""Promises that the types make, each shown by a program mypy must reject beside one it must accept.

To add a case, add an entry to CASES. A line that mypy must reject ends with `# rejected: <error code>`.
Every other line must pass, so write the correct twin of each wrong line beside it. All cases are checked
in one mypy run with the project's own settings.
"""

from __future__ import annotations

import ast
import re
import subprocess
import sys
from pathlib import Path

import pytest
from pydantic import BaseModel

from src.orchestrator.gates import RunResult
from src.orchestrator.schemas import StageName
from src.orchestrator.stage2_schemas import Attempt, CodeQuote, QuoteCheckedCode, StageFailure
from src.sandbox.results import AttemptOutcome, BrowserRecord, SetupProblem

ROOT = Path(__file__).parent.parent
MARK = re.compile(r"# rejected: ([a-z-]+)$")
FOUND = re.compile(r"^(?P<file>[^:]+):(?P<line>\d+): error: (?P<text>.*)\[(?P<code>[a-z-]+)\]$")

CASES: dict[str, str] = {
    "a_model_answer_is_not_quote_checked_code": """
from src.orchestrator.gates import RunResult
from src.orchestrator.stage2_schemas import Attempt, SuspectedCode, QuoteCheckedCode

def wrong(ways: list[Attempt], answer: SuspectedCode) -> RunResult:
    return RunResult(ways=ways, suspected_code=answer)  # rejected: arg-type

def wrong_copy(result: RunResult, answer: SuspectedCode) -> RunResult:
    return result.with_suspected_code(answer)  # rejected: arg-type

def right(ways: list[Attempt], checked: QuoteCheckedCode) -> RunResult:
    return RunResult(ways=ways, suspected_code=checked).with_suspected_code(checked)
""",
    "a_copy_names_a_real_field_with_its_own_type": """
from src.orchestrator.gates import RunResult
from src.orchestrator.stage2_schemas import StageFailure
from src.sandbox.results import AttemptOutcome, BrowserRecord

def wrong(result: RunResult, failure: StageFailure) -> RunResult:
    return result.stopped_by(failure, other_round_way=[])  # rejected: call-arg

def wrong_value(record: BrowserRecord) -> BrowserRecord:
    return record.with_outcome("passed")  # rejected: arg-type

def right(result: RunResult, failure: StageFailure, record: BrowserRecord) -> tuple[RunResult, BrowserRecord]:
    return result.stopped_by(failure, other_round_ways=[]), record.with_outcome(AttemptOutcome.PASSED)
""",
    "a_model_constructor_checks_names_and_types": """
from src.orchestrator.stage2_schemas import CodeQuote
from src.sandbox.results import AttemptOutcome, BrowserRecord

def wrong() -> BrowserRecord:
    return BrowserRecord(outcome="banana", exit_code=1, repro_script_path="r.py", artifacts_dir="a")  # rejected: arg-type

def wrong_name() -> CodeQuote:
    return CodeQuote(file="a.js", quote="b", whyy="c")  # rejected: call-arg

def right() -> tuple[BrowserRecord, CodeQuote]:
    record = BrowserRecord(outcome=AttemptOutcome.PASSED, exit_code=0, repro_script_path="r.py", artifacts_dir="a")
    return record, CodeQuote(file="a.js", quote="b", why="c")
""",
    "ask_returns_the_schema_it_was_given": """
from langchain_core.language_models import BaseChatModel
from src.orchestrator.models import ask
from src.orchestrator.stage2_schemas import FailureOpinion, CheckPlan

def wrong(llm: BaseChatModel) -> CheckPlan:
    return ask(llm, FailureOpinion, [], who="Reproduce stage")  # rejected: return-value

def right(llm: BaseChatModel) -> int:
    return len(ask(llm, CheckPlan, [], who="Reproduce stage").ways_in)
""",
    "an_evidence_value_is_checked_before_use": """
from src.sandbox.results import PageEvidence

def wrong(evidence: PageEvidence) -> bool:
    return evidence.network_responses[0]["status"] >= 400  # rejected: operator

def right(evidence: PageEvidence) -> bool:
    status = evidence.network_responses[0].get("status")
    return isinstance(status, int) and status >= 400
""",
    "a_stop_reason_is_one_of_the_listed_reasons": """
from src.orchestrator.gates import RunResult

def wrong(result: RunResult) -> bool:
    return result.stop_reason == "setup_problm"  # rejected: comparison-overlap

def right(result: RunResult) -> bool:
    return result.stop_reason == "setup_problem"
""",
    "a_log_line_names_a_stage_and_holds_only_json": """
from pathlib import Path
from src.orchestrator.event_logger import EventLogger
from src.orchestrator.schemas import EventType, StageName

def wrong(logger: EventLogger, run_id: str) -> None:
    logger.log(run_id, "reproduce", EventType.STAGE_FAILED)  # rejected: arg-type
    logger.log(run_id, StageName.REPRODUCE, EventType.STAGE_STARTED, {"repo_root": Path(".")})  # rejected: dict-item

def right(logger: EventLogger, run_id: str) -> None:
    logger.log(run_id, StageName.REPRODUCE, EventType.STAGE_STARTED, {"repo_root": str(Path("."))})
""",
    "a_stage_keeps_its_signature_under_tracing": """
from pathlib import Path
from src.orchestrator.models import get_model
from src.orchestrator.reproduce import run_reproduce
from src.orchestrator.schemas import StageName
from src.orchestrator.stage1_intent import run_stage1
from src.orchestrator.state import SharedState

def wrong(state: SharedState, feature_map: str, target_url: str, folder: Path) -> None:
    run_stage1(state["run_id"])  # rejected: arg-type
    run_reproduce(state, feature_map, target_url, folder)  # rejected: call-arg
    get_model("reproduce")  # rejected: arg-type

def right(state: SharedState, feature_map: str, target_url: str, folder: Path) -> None:
    run_stage1(state)
    run_reproduce(state, feature_map=feature_map, target_url=target_url, artifacts_dir=folder)
    get_model(StageName.REPRODUCE)
""",
    "a_browser_runner_takes_address_folder_and_check_spec": """
from pathlib import Path
from src.orchestrator.reproduce import RunnerFn, try_way
from src.orchestrator.stage2_schemas import CheckPlan, WayIn
from src.sandbox.check_spec import CheckSpec
from src.sandbox.results import BrowserRecord

def swapped(attempt_dir: Path, target_url: str, check: CheckSpec) -> BrowserRecord:
    raise NotImplementedError

def wrong(plan: CheckPlan, way: WayIn, folder: Path) -> None:
    try_way(plan, way, 1, "http://site/", folder, swapped)  # rejected: arg-type

def right(plan: CheckPlan, way: WayIn, folder: Path, runner: RunnerFn) -> None:
    try_way(plan, way, 1, "http://site/", folder, runner)
""",
    "a_message_list_holds_only_messages": """
from langchain_core.messages import BaseMessage, ToolMessage
from src.orchestrator.investigate import _compact_messages_for_summary

def wrong(messages: list[BaseMessage]) -> list[str]:
    _compact_messages_for_summary([{"role": "tool", "content": "x"}])  # rejected: list-item
    return [m.tool_call_id for m in _compact_messages_for_summary(messages)]  # rejected: attr-defined

def right(messages: list[BaseMessage]) -> list[str]:
    return [m.tool_call_id for m in _compact_messages_for_summary(messages) if isinstance(m, ToolMessage)]
""",
    "the_search_agent_takes_a_model_and_gives_steps_to_check": """
from pathlib import Path
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import HumanMessage
from src.orchestrator.repo_agent import create_repo_agent

def wrong(root: Path, llm: BaseChatModel, question: HumanMessage) -> None:
    create_repo_agent(root, llm.bind_tools([]), system_prompt="Find the code.")  # rejected: arg-type
    agent = create_repo_agent(root, llm, system_prompt="Find the code.")
    for step in agent.stream({"messages": [question]}, stream_mode="updates"):  # rejected: arg-type
        print(step["messages"])  # rejected: index

def right(root: Path, llm: BaseChatModel, question: HumanMessage) -> int:
    agent = create_repo_agent(root, llm, system_prompt="Find the code.")
    return sum(isinstance(step, dict) for step in agent.stream({"messages": [question]}, stream_mode="values"))
""",
    "a_copy_with_keys_hidden_is_not_the_type_that_went_in": """
from src.orchestrator.redaction import hide_secrets, hide_secrets_in_text

def wrong(error: str, attempts: int) -> str:
    total = hide_secrets(attempts) + 1  # rejected: operator
    return hide_secrets(error)  # rejected: return-value

def right(error: str, attempts: int) -> str:
    hidden = hide_secrets(attempts)
    total = hidden + 1 if isinstance(hidden, int) else 0
    return hide_secrets_in_text(error) + str(total)
""",
    "a_trace_is_serialized_before_its_keys_are_hidden": """
from pydantic import JsonValue
from src.orchestrator.redaction import own_secret_keys
from src.orchestrator.tracing import _redact_json, redact_trace

def wrong(run: object) -> JsonValue:
    return _redact_json(run, own_secret_keys())  # rejected: arg-type

def wrong_reader(run: object) -> str:
    return redact_trace(run)["inputs"]  # rejected: index

def right(run: object) -> JsonValue:
    return redact_trace(run)
""",
    "a_prompt_command_argument_has_a_name_and_a_type": """
from pathlib import Path
from src.orchestrator.prompt_cli import _Args, build_parser
from src.orchestrator.prompt_registry import diff_prompts

def wrong(argv: list[str]) -> str:
    args = build_parser().parse_args(argv, namespace=_Args())
    folder: Path = args.prompt_dir  # rejected: attr-defined
    return diff_prompts(args.prompt_id, args.version, args.to_version, prompts_dir=folder)  # rejected: arg-type

def right(argv: list[str]) -> str:
    args = build_parser().parse_args(argv, namespace=_Args())
    return diff_prompts(args.prompt_id, args.from_version, args.to_version, prompts_dir=args.prompts_dir)
""",
    "a_runner_reply_is_read_by_its_field_names": """
from pathlib import Path
from src.sandbox.check_spec import CheckSpec
from src.sandbox.launch import ContainerResult
from src.sandbox.runner_client import request

def wrong(folder: Path, check: CheckSpec) -> bool:
    return request("run", folder, check)["exit_cod"] == 0  # rejected: call-overload

def wrong_name(done: ContainerResult) -> str:
    return done.std_err or done.stdout  # rejected: attr-defined

def wrong_count(code: int, output: str, errors: str) -> ContainerResult:
    return ContainerResult(exit_code=code, stdout=output, stderr=errors)  # rejected: call-arg

def right(folder: Path, check: CheckSpec) -> ContainerResult:
    done = request("run", folder, check)
    return ContainerResult(exit_code=done.exit_code, stdout=done.stdout, stderr=done.stderr, timeout_error=None)
""",
    "the_runner_reads_only_a_setting_that_main_loads": """
import queue
from src.sandbox.runner_service import Settings, handle_request

def wrong(raw: bytes, free: queue.SimpleQueue[str]) -> None:
    handle_request(raw, {"BF_RUNS_DIR": "/runs", "BF_TARGET_URL": "http://site/", "BF_SANDBOX_IMAGE": "image"}, free)  # rejected: typeddict-item

def wrong_name(settings: Settings) -> str:
    return settings["BF_IMAGE"]  # rejected: typeddict-item

def right(raw: bytes, free: queue.SimpleQueue[str], settings: Settings) -> str:
    handle_request(raw, {"BF_RUNS_DIR": "/runs", "BF_TARGET_URL": "http://site/", "BF_SANDBOX_IMAGE": "image", "BF_WEBSITE": "site"}, free)
    return settings["BF_SANDBOX_IMAGE"]
""",
    "only_a_checked_run_id_names_a_folder": """
from pathlib import Path
from src.sandbox.check_spec import CheckSpec
from src.sandbox.runner_service import parse_request, prepare_attempt

def wrong(runs: Path, unchecked: str, check: CheckSpec) -> Path:
    return prepare_attempt(runs, unchecked, 1, check)  # rejected: arg-type

def swapped(runs: Path, raw: bytes) -> Path:
    run_id, attempt, check = parse_request(raw)
    return prepare_attempt(runs, check, attempt, run_id)  # rejected: arg-type

def right(runs: Path, raw: bytes) -> Path:
    run_id, attempt, check = parse_request(raw)
    return prepare_attempt(runs, run_id, attempt, check)
""",
    "a_playwright_call_in_the_browser_container_is_checked": """
from playwright.sync_api import Page, Playwright
from src.sandbox.check_spec import CheckStep
from src.sandbox.container_entry import _launch_browser, _run_step

def wrong(playwright: Playwright, page: Page, step: CheckStep) -> None:
    _launch_browser(playwright).new_contxt()  # rejected: attr-defined
    _run_step(step, page)  # rejected: arg-type

def right(playwright: Playwright, page: Page, step: CheckStep) -> None:
    _launch_browser(playwright).new_context()
    _run_step(page, step)
""",
    "a_check_reads_only_names_that_its_stage_writes": """
from prompt_checks.checks import OpinionAnswer, SummaryAnswer

def wrong(answer: SummaryAnswer, judged: OpinionAnswer) -> bool:
    guessed = answer.summary.possible_failures.strip()  # rejected: attr-defined
    return bool(guessed) and judged.opinion.confidence >= 0.6  # rejected: union-attr

def right(answer: SummaryAnswer, judged: OpinionAnswer) -> bool:
    guessed = answer.summary.possible_failure.strip()
    return bool(guessed) and judged.opinion is not None and judged.opinion.confidence >= 0.6
""",
    "a_case_of_one_prompt_does_not_fit_the_check_of_another": """
from prompt_checks.checks import CheckResult, OpinionAnswer, SummaryAnswer, check_classify_bug_diagnosis, check_extract_bug_intent
from prompt_checks.datasets import OpinionExpected, PlanExpected, SummaryExpected

def wrong(answer: SummaryAnswer, expected: OpinionExpected) -> CheckResult:
    return check_extract_bug_intent(answer, expected)  # rejected: arg-type

def wrong_answer(answer: SummaryAnswer, expected: OpinionExpected) -> CheckResult:
    return check_classify_bug_diagnosis(answer, expected)  # rejected: arg-type

def wrong_expectation(expected: PlanExpected) -> bool:
    return "#total" in expected.must_chek  # rejected: attr-defined

def right(answer: SummaryAnswer, judged: OpinionAnswer, summary: SummaryExpected, opinion: OpinionExpected) -> bool:
    return check_extract_bug_intent(answer, summary).passed and check_classify_bug_diagnosis(judged, opinion).passed
""",
    "a_prompt_name_is_one_of_the_listed_names_and_each_has_a_branch": """
from prompt_checks.checks import CheckResult, check_case
from prompt_checks.datasets import CheckCase, PromptId, load_dataset, unsupported

def wrong() -> list[CheckCase]:
    return load_dataset("plan_page_step")  # rejected: arg-type

def wrong_check(case: CheckCase) -> CheckResult:
    return check_case("classify_bug_diagnoses", {}, case.expected)  # rejected: arg-type

def wrong_branches(prompt_id: PromptId) -> str:
    match prompt_id:
        case "extract_bug_intent" | "plan_page_steps" | "classify_bug_diagnosis":
            return "has a stage"
        case _:
            unsupported(prompt_id)  # rejected: arg-type

def right(prompt_id: PromptId) -> str:
    load_dataset("plan_page_steps")
    match prompt_id:
        case "extract_bug_intent" | "plan_page_steps" | "classify_bug_diagnosis" | "investigate_codebase":
            return "has a stage"
        case _:
            unsupported(prompt_id)
""",
    "a_langsmith_row_is_read_by_the_names_langsmith_declares": """
from langsmith.evaluation._runner import ExperimentResultRow

def wrong(row: ExperimentResultRow) -> str | None:
    return row["run"].err  # rejected: attr-defined

def wrong_time(row: ExperimentResultRow) -> float:
    return (row["run"].end_time - row["run"].start_time).total_seconds()  # rejected: operator

def wrong_score(row: ExperimentResultRow) -> list[float]:
    return [float(item.score) for item in row["evaluation_result"]["results"]]  # rejected: typeddict-item

def right(row: ExperimentResultRow) -> tuple[str | None, float, list[float]]:
    run = row["run"]
    seconds = (run.end_time - run.start_time).total_seconds() if run.end_time is not None else 0.0
    return run.error, seconds, [float(item.score) for item in row["evaluation_results"]["results"] if item.score is not None]
""",
    "every_ending_of_a_run_is_handled": """
from src.orchestrator.finished_run import Crashed, Ending, StoppedAfterReading, Tested

def wrong(ending: Ending) -> str:  # rejected: return
    match ending:
        case StoppedAfterReading():
            return "stopped after reading"
        case Tested():
            return "tested"

def right(ending: Ending) -> str:
    match ending:
        case StoppedAfterReading():
            return "stopped after reading"
        case Tested():
            return "tested"
        case Crashed():
            return "crashed"
""",
    "only_the_recorder_says_there_was_no_answer": """
from src.orchestrator.finished_run import FinishedRun, StoppedAfterReading
from src.orchestrator.gates import ReadingResult
from src.records.record import NoAnswer, Place, RunRecord

def wrong(empty: NoAnswer) -> FinishedRun:
    return FinishedRun(run_id="0123456789ab", ended_at="t", ending=empty, attempts=[], steps=[], tokens={}, bug_finder_commit="c")  # rejected: arg-type

def wrong_reason() -> NoAnswer:
    return NoAnswer(reason="it broke somehow")  # rejected: arg-type

def wrong_name(place: Place, empty: NoAnswer) -> RunRecord:
    return RunRecord(run_id="0123456789ab", place=place, report="r", started_at="t", finished=empty, files=[], customer="acme")  # rejected: call-arg

def wrong_version(place: Place, empty: NoAnswer) -> RunRecord:
    return RunRecord(record_version=2, run_id="0123456789ab", place=place, report="r", started_at="t", finished=empty, files=[])  # rejected: arg-type

def right(place: Place, reading: ReadingResult) -> tuple[RunRecord, RunRecord]:
    ending = StoppedAfterReading(reading=reading)
    run = FinishedRun(run_id="0123456789ab", ended_at="t", ending=ending, attempts=[], steps=[], tokens={}, bug_finder_commit="c")
    empty = NoAnswer(reason="empty_output", exit_code=1)
    saved = RunRecord(run_id="0123456789ab", place=place, report="r", started_at="t", finished=run, files=[])
    return saved, RunRecord(run_id="0123456789ab", place=place, report="r", started_at="t", finished=empty, files=[])
""",
}


@pytest.fixture(scope="module")
def rejected(tmp_path_factory: pytest.TempPathFactory) -> dict[str, dict[int, tuple[str, str]]]:
    """Run mypy once over every case, and return each case's errors as line -> (code, message)."""
    folder = tmp_path_factory.mktemp("contracts")
    for name, source in CASES.items():
        (folder / f"{name}.py").write_text(source, encoding="utf-8")
    run = subprocess.run(
        [sys.executable, "-m", "mypy", "--config-file", "pyproject.toml", "--no-error-summary", "--no-pretty",
         "--hide-error-context", *(str(folder / f"{name}.py") for name in CASES)],
        cwd=ROOT, capture_output=True, text=True, timeout=300,
    )
    found: dict[str, dict[int, tuple[str, str]]] = {name: {} for name in CASES}
    other: list[str] = []
    for line in (run.stdout + run.stderr).splitlines():
        match = FOUND.match(line)
        if match and Path(match["file"]).stem in found:
            found[Path(match["file"]).stem][int(match["line"])] = (match["code"], match["text"].strip())
        elif ": note: " not in line:
            other.append(line)
    assert not other, "mypy said something outside the cases:\n" + "\n".join(other)
    return found


@pytest.mark.parametrize("name", CASES)
def test_mypy_rejects_only_the_marked_lines(name: str, rejected: dict[str, dict[int, tuple[str, str]]]) -> None:
    lines = CASES[name].splitlines()
    marked = {number: mark[1] for number, line in enumerate(lines, 1) if (mark := MARK.search(line))}
    assert marked, "a case needs at least one line that mypy must reject"
    found = rejected[name]
    for number in sorted(set(marked) | set(found)):
        code, message = found.get(number, ("nothing", ""))
        assert code == marked.get(number, "nothing"), f"line {number}: {lines[number - 1].strip()}\nmypy: {message or 'no error'}"


RECORD = BrowserRecord(outcome=AttemptOutcome.ASSERTION_FAILED, exit_code=1, repro_script_path="r.py", artifacts_dir="a")
WAY = Attempt(label="page", steps=["click pay"], failed_step=0, script="", record=RECORD)
RESULT = RunResult(ways=[WAY])
CHECKED_CODE = QuoteCheckedCode(causes=[CodeQuote(file="pay.js", quote="onClick={() => {}}", why="Does nothing")])
FAILURE = StageFailure(stage=StageName.CLASSIFY, error_type="RuntimeError", error="no answer")
# One entry for each method that copies a model with changed fields. The key is `<class>.<method>`.
COPIES: dict[str, tuple[BaseModel, BaseModel, dict[str, object]]] = {
    "BrowserRecord.numbered": (RECORD, RECORD.numbered(3), {"attempt": 3}),
    "BrowserRecord.with_outcome": (RECORD, RECORD.with_outcome(AttemptOutcome.ENV_ERROR), {"outcome": AttemptOutcome.ENV_ERROR}),
    "BrowserRecord.blocked_by": (
        RECORD,
        RECORD.blocked_by(SetupProblem.APP_TO_ENVIRONMENT, "no key"),
        {"outcome": AttemptOutcome.SETUP_BLOCKED, "setup_problem": SetupProblem.APP_TO_ENVIRONMENT, "error": "no key"},
    ),
    "RunResult.with_other_round": (RESULT, RESULT.with_other_round([WAY]), {"other_round_ways": [WAY]}),
    "RunResult.judged_in_round": (RESULT, RESULT.judged_in_round(2), {"opinion_round": 2}),
    "RunResult.with_suspected_code": (RESULT, RESULT.with_suspected_code(CHECKED_CODE), {"suspected_code": CHECKED_CODE}),
    "RunResult.not_tested": (RESULT, RESULT.not_tested("no feature map"), {"not_tested_because": "no feature map"}),
    "RunResult.stopped_by": (
        RESULT,
        RESULT.stopped_by(FAILURE, [WAY]),
        {"stage_error": FAILURE, "other_round_ways": [WAY]},
    ),
}


@pytest.mark.parametrize(
    "original, copy, changed", COPIES.values(), ids=[", ".join(changed) for _, _, changed in COPIES.values()]
)
def test_a_copy_method_changes_only_the_fields_it_names(
    original: BaseModel, copy: BaseModel, changed: dict[str, object]
) -> None:
    """The methods hold field names as text, which mypy can't check. A wrong name would be stored and never read."""
    fields = set(type(original).model_fields)
    assert set(vars(copy)) == fields, "the copy holds a name that is not a field"
    assert copy is not original
    for name in fields:
        assert getattr(copy, name) == changed.get(name, getattr(original, name)), name


def _is_changed_copy(node: ast.AST) -> bool:
    return (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "model_copy"
        and any(keyword.arg in ("update", None) for keyword in node.keywords)
    )


def _copy_methods(source: str) -> set[str]:
    """The methods that call model_copy(update=...), each as `<class>.<method>`."""
    return {
        f"{cls.name}.{method.name}"
        for cls in ast.walk(ast.parse(source))
        if isinstance(cls, ast.ClassDef)
        for method in cls.body
        if isinstance(method, ast.FunctionDef) and any(_is_changed_copy(node) for node in ast.walk(method))
    }


def test_every_copy_method_is_in_copies() -> None:
    """The test above only checks the methods that COPIES lists, so a method left out could hold a misspelled field."""
    assert _copy_methods("class M:\n    def f(self):\n        return self.model_copy(update={'a': 1})\n") == {"M.f"}
    assert _copy_methods("class M:\n    def f(self):\n        return self.model_copy()\n") == set()
    found: set[str] = set()
    for folder in ("src", "prompt_checks"):
        for path in sorted((ROOT / folder).rglob("*.py")):
            found |= _copy_methods(path.read_text(encoding="utf-8"))
    assert found == set(COPIES)


def _untyped_copies(source: str) -> list[int]:
    """Lines that call model_copy(update=...) outside a method of a model class."""
    tree = ast.parse(source)
    own = {id(node) for cls in ast.walk(tree) if isinstance(cls, ast.ClassDef) for node in ast.walk(cls)}
    return [
        node.lineno
        for node in ast.walk(tree)
        if _is_changed_copy(node)
        and not (id(node) in own and isinstance(node.func.value, ast.Name) and node.func.value.id == "self")
    ]


def test_a_changed_copy_is_only_made_inside_the_model() -> None:
    """model_copy(update=...) takes any name and any value, so only a model's own named method may call it."""
    assert _untyped_copies("def f(record):\n    return record.model_copy(update={'outcom': 1})\n") == [2]
    assert _untyped_copies("class M:\n    def f(self, other):\n        return other.model_copy(update={})\n") == [3]
    assert _untyped_copies("class M:\n    def f(self):\n        return self.model_copy(update={'a': 1})\n") == []
    for folder in ("src", "prompt_checks"):
        for path in sorted((ROOT / folder).rglob("*.py")):
            lines = _untyped_copies(path.read_text(encoding="utf-8"))
            assert not lines, f"{path}: lines {lines} copy a model with update= outside its own method"
