"""Unit tests for Stage 2: plan the steps, try the page, judge a failed step, and find its code."""

from __future__ import annotations

import http.server
import json
import os
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

import pytest
from langchain_anthropic import ChatAnthropic
from langchain_core.exceptions import ModelRateLimitError, OutputParserException
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langchain_core.tools import tool
from langchain_google_genai import ChatGoogleGenerativeAI
from langchain_openai import ChatOpenAI
from langgraph.errors import GraphRecursionError

from src.orchestrator import classify, cli, investigate, models, reproduce, stage1_intent, stage2_repro
from src.orchestrator.event_logger import EventLogger
from src.orchestrator.gates import RunResult
from src.orchestrator.repo_agent import create_repo_agent, load_feature_map
from src.orchestrator.schemas import ReportSummary, BugReportInput, RunStatus
from src.orchestrator.stage2_prompts import _format_page_evidence, build_failure_opinion_messages
from src.orchestrator.stage2_repro import run_stage2
from src.sandbox import docker_runner
from src.sandbox.runner_client import RunnerError
from src.orchestrator.stage2_schemas import (
    Attempt,
    SuspectedCode,
    CodeQuote,
    FailureOpinion,
    CheckPlan,
    Step,
    TriageTag,
    WayIn,
)
from src.orchestrator.state import SharedState, create_initial_state
from src.sandbox.check_spec import CheckSpec
from src.sandbox.results import AttemptOutcome, BrowserRecord, PageEvidence

MAP = "| Hero | `open-hero` | `src/App.js` |\n| Header | `open-header` | `src/Nav.js` |\n`join-dialog` opens. `join-email`"
QUOTE = "onClick={() => {}}"


class _FakeStage2Model(BaseChatModel):
    """Scripted BaseChatModel supporting Deep Agents tool calls and structured outputs."""

    tool_replies: list[Any] = []
    structured_outputs: dict[type[Any], list[Any]] = {}
    capture: dict[str, Any] = {}
    loop_forever: bool = False

    def _generate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: Any = None,
        **kwargs: Any,
    ) -> ChatResult:
        self.capture.setdefault("first_search_prompt", "\n".join(m.text for m in messages))
        calls = self.capture.setdefault("tool_loop_calls", [])
        calls.append(len(messages))
        if self.loop_forever:
            msg = AIMessage(
                content="",
                tool_calls=[{"id": f"loop-{len(calls)}", "name": "ls", "args": {"path": "/"}}],
            )
            return ChatResult(generations=[ChatGeneration(message=msg)])
        msg = self.tool_replies.pop(0) if self.tool_replies else AIMessage(content="Done.")
        if isinstance(msg, BaseException):
            raise msg
        return ChatResult(generations=[ChatGeneration(message=msg)])

    def bind_tools(self, tools: Any, **kwargs: Any) -> _FakeStage2Model:
        self.capture["bound_tools"] = [getattr(t, "name", str(t)) for t in tools]
        return self

    def with_structured_output(self, schema: type[Any], **kwargs: Any) -> Any:
        outputs = self.structured_outputs[schema]
        capture = self.capture

        class _Structured:
            def invoke(self, messages: list[Any]) -> Any:
                capture.setdefault("structured_calls", []).append((schema.__name__, messages))
                val = outputs.pop(0)
                if isinstance(val, BaseException):
                    raise val
                return val

        return _Structured()

    @property
    def _llm_type(self) -> str:
        return "fake-stage2"


def _way(name: str) -> WayIn:
    return WayIn(label=name, steps=[Step(action="click", name=name), Step(action="see", name="join-dialog")])


def _plan(*names: str) -> CheckPlan:
    return CheckPlan(ways_in=[_way(name) for name in names], then=[Step(action="see", name="join-email")])


def _judge(match: str = "same_problem", tag: TriageTag = TriageTag.UI_FUNCTIONAL, why: str = "Nothing opened") -> FailureOpinion:
    return FailureOpinion(problem_match=match, triage_tag=tag, confidence=0.9, evidence_summary=why)


def _suspected(file: str = "src/App.js", quote: str = QUOTE) -> SuspectedCode:
    return SuspectedCode(causes=[CodeQuote(file=file, quote=quote, why="The click does nothing.")])


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    (root / "src").mkdir(parents=True)
    (root / "feature_map.md").write_text(MAP, encoding="utf-8")
    (root / "src" / "App.js").write_text(f"export const Hero = () => (\n  <button {QUOTE}>Join</button>\n);\n", encoding="utf-8")
    return root


class _Run:
    """One Stage 2 run with a scripted model and a fake browser that fails at the given text in the test."""

    def __init__(self, repo: Path, fails_at: list[str | None], **answers: list[Any]) -> None:
        self.repo, self.fails_at, self.attempts = repo, fails_at, []
        self.page = PageEvidence(aria_snapshot="- button Join")
        self.error = "Locator expected to be visible"
        self.kind = 1
        self.model = _FakeStage2Model(structured_outputs={
            CheckPlan: answers.get("plans", []), FailureOpinion: answers.get("judged", []), SuspectedCode: answers.get("found", []),
        })
        self.state: SharedState = create_initial_state(BugReportInput(text="Joining does not work"), run_id="run-1")
        self.state["summary"] = ReportSummary(page="/", expected_behavior="Form opens", actual_behavior="Nothing", possible_failure="?")
        self.log = repo.parent / "log.jsonl"

    def browser(self, target_url: str, attempt_dir: Path, check: CheckSpec) -> BrowserRecord:
        text = self.fails_at[len(self.attempts)]
        self.attempts.append(attempt_dir.name)
        if text == "page.goto":
            step_idx: int | None = None
            stmt: str | None = f"open {check.route}"
        elif text:
            needle = text.strip("'").removesuffix("()").lstrip(".")
            step_idx = next((idx for idx, step in enumerate(check.steps) if needle in step.describe()), None)
            stmt = check.steps[step_idx].describe() if step_idx is not None else None
        else:
            step_idx, stmt = None, None
        kind = self.kind if text else 0
        return BrowserRecord(
            outcome=[AttemptOutcome.PASSED, AttemptOutcome.ASSERTION_FAILED, AttemptOutcome.SCRIPT_ERROR, AttemptOutcome.ENV_ERROR][kind],
            exit_code=kind, failing_step=step_idx, failing_statement=stmt,
            error=self.error if text else None, page_evidence=self.page if text else None,
            repro_script_path=str(attempt_dir / "check.json"), artifacts_dir=str(attempt_dir / "artifacts"),
        )

    def go(self) -> RunResult:
        return run_stage2(
            self.state, self.repo, "http://site/", self.repo.parent / "art",
            model=self.model, logger=EventLogger(self.log), runner_fn=self.browser,
        )

    def asked(self) -> list[str]:
        return [name for name, _ in self.model.capture.get("structured_calls", [])]

    def message(self, name: str, number: int = 0) -> str:
        return [m for n, m in self.model.capture["structured_calls"] if n == name][number][1].content


def test_every_way_in_is_tried_and_code_is_read_only_after_a_failure(repo: Path) -> None:
    run = _Run(repo, ["'join-dialog'", None], plans=[_plan("open-hero", "open-header")], judged=[_judge()], found=[_suspected()])
    result = run.go()

    assert run.attempts == ["attempt_1", "attempt_2"]
    assert run.asked() == ["CheckPlan", "FailureOpinion", "SuspectedCode"]
    assert (result.problem_seen, result.stop_reason, result.suspected_files) == (True, None, ["src/App.js"])
    assert result.tried[0] == "open-hero: FAILED at 'see join-dialog'. Steps that worked before it: click open-hero"
    assert "every step worked" in result.tried[1]
    assert result.repro_script_path and "attempt_1" in result.repro_script_path
    # Every model gets the feature map, and the first two also get the user's own words.
    prompts = ["\n".join(str(m.content) for m in sent) for _, sent in run.model.capture["structured_calls"]]
    assert all(MAP in prompt for prompt in prompts[:2]) and all("Joining does not work" in prompt for prompt in prompts[:2])
    assert MAP in run.model.capture["first_search_prompt"]
    assert "missing code, quote the line next to where it belongs" in prompts[2]
    # The search is told what fails and what works, so it can compare them.
    question = next(m for m in run.model.capture["structured_calls"][-1][1] if m.type == "human").content
    assert "FAILED at 'see join-dialog'" in question and "open-header: every step worked" in question
    stages = [json.loads(line)["stage"] for line in run.log.read_text(encoding="utf-8").splitlines()]
    assert stages == ["reproduce"] * 2 + ["classify"] * 2 + ["investigate"] * 2


def test_a_working_page_is_never_judged_or_searched(repo: Path) -> None:
    run = _Run(repo, [None, None], plans=[_plan("open-hero", "open-header")])
    result = run.go()
    assert result.stop_reason == "problem_not_seen" and result.status == RunStatus.NEEDS_A_PERSON
    assert run.asked() == ["CheckPlan"], "no model may turn a working page into a bug"


@pytest.mark.parametrize(
    ("error", "stop_reason"),
    [
        ("Timeout. <div class='banner'></div> intercepts pointer events", None),
        ("Timeout. waiting for get_by_test_id", None),
        ("strict mode violation: resolved to 2 elements", "could_not_test"),
    ],
)
def test_a_click_that_cannot_happen_is_a_failed_step(repo: Path, error: str, stop_reason: str | None) -> None:
    run = _Run(repo, [".click()"] * 2, plans=[_plan("open-hero"), _plan("open-hero")], judged=[_judge()], found=[_suspected()])
    run.kind, run.error = 2, error
    assert run.go().stop_reason == stop_reason


@pytest.mark.parametrize("tag", [TriageTag.CONFIG_ENV, TriageTag.INFRA_DEPENDENCY])
def test_a_setup_problem_is_not_a_bug(repo: Path, tag: TriageTag) -> None:
    run = _Run(repo, ["'join-email'"], plans=[_plan("open-hero")], judged=[_judge(tag=tag)])
    result = run.go()
    assert (result.stop_reason, result.problem_seen) == ("setup_problem", False)
    assert run.asked() == ["CheckPlan", "FailureOpinion"], "no second plan and no code search"


def test_a_missing_setting_shown_on_the_page_stops_without_asking_a_model(repo: Path) -> None:
    run = _Run(repo, ["'join-email'"] * 2, plans=[_plan("open-hero", "open-header")])
    run.page = PageEvidence(status_and_alerts=[{"text": "Verification is not configured yet.", "visible": True}])
    result = run.go()
    assert result.stop_reason == "setup_problem"
    assert "Verification is not configured yet." in result.tried[0]
    assert run.asked() == ["CheckPlan"]


@pytest.mark.parametrize("kind", [1, 2, 3])
def test_a_page_that_never_opened_is_not_a_bug_and_not_a_wrong_plan(repo: Path, kind: int) -> None:
    run = _Run(repo, ["page.goto"] * 2, plans=[_plan("open-hero", "open-header")])
    run.kind, run.error = kind, "Page.goto: Timeout 15000ms exceeded.\nCall log:"
    result = run.go()
    assert (result.stop_reason, result.problem_seen) == ("could_not_test", False)
    assert result.tried[0] == "open-hero: could not be tried (Page.goto: Timeout 15000ms exceeded.)"
    assert "Page.goto: Timeout" in run.log.read_text(encoding="utf-8")
    assert run.asked() == ["CheckPlan"] and len(run.attempts) == 2


def test_ways_run_together_and_results_keep_the_order_of_the_plan(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("BF_RUNNER_SOCKET", "runner.sock")
    second_done = threading.Event()

    def _browser(target_url: str, attempt_dir: Path, check: CheckSpec) -> BrowserRecord:
        if attempt_dir.name == "attempt_1":
            assert second_done.wait(5), "the second test must not wait for the first"
        else:
            second_done.set()
        return BrowserRecord(outcome=AttemptOutcome.PASSED, exit_code=0, repro_script_path="check.json", artifacts_dir="a")

    run = _Run(repo, [], plans=[_plan("open-hero", "open-header")])
    monkeypatch.setattr(run, "browser", _browser)
    assert [line.split(":")[0] for line in run.go().tried] == ["open-hero", "open-header"]
    assert [way.record.attempt for way in run.state["attempts"]] == [1, 2]


def test_without_the_runner_tests_share_one_website_so_they_run_one_at_a_time(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("BF_RUNNER_SOCKET", raising=False)
    run, busy = _Run(repo, [None] * 3, plans=[_plan("open-hero", "open-header", "open-hero")]), threading.Lock()

    def _browser(target_url: str, attempt_dir: Path, check: CheckSpec) -> BrowserRecord:
        assert busy.acquire(blocking=False), "two tests used the only website together"
        try:
            time.sleep(0.02)
            return _Run.browser(run, target_url, attempt_dir, check)
        finally:
            busy.release()

    run.browser = _browser
    assert run.go().stop_reason == "problem_not_seen"


@pytest.mark.parametrize(
    ("second_fails", "second_judge", "stop_reason"),
    [(None, [], "problem_not_seen"), ("'join-dialog'", ["same_problem"], None), ("'join-dialog'", ["unclear"], "different_problem")],
)
def test_wrong_steps_are_corrected_once(repo: Path, second_fails: str | None, second_judge: list[str], stop_reason: str | None) -> None:
    run = _Run(
        repo, ["'join-email'", second_fails], plans=[_plan("open-hero"), _plan("open-header")],
        judged=[_judge("different_problem", why="THE DRAWER WAS CLOSED"), *map(_judge, second_judge)], found=[_suspected()],
    )
    assert run.go().stop_reason == stop_reason
    assert run.attempts == ["attempt_1", "attempt_2"]
    assert "THE DRAWER WAS CLOSED" in run.message("CheckPlan", 1) and "- button Join" in run.message("CheckPlan", 1)
    assert len(run.state["attempts"]) == 2


def test_a_correction_gets_the_evidence_of_the_test_that_was_judged(repo: Path) -> None:
    run = _Run(repo, [], plans=[_plan("open-hero", "open-header"), _plan("open-hero")], judged=[_judge("different_problem")])
    errors = iter(["FIRST PAGE NEVER OPENED", "HEADER DID NOTHING", None])
    failed_at = {"FIRST PAGE NEVER OPENED": "page.goto", "HEADER DID NOTHING": "'join-email'", None: None}

    def _browser(target_url: str, attempt_dir: Path, check: CheckSpec) -> BrowserRecord:
        run.error = error = next(errors)
        run.fails_at.append(failed_at[error])
        return _Run.browser(run, target_url, attempt_dir, check)

    run.browser = _browser
    assert run.go().stop_reason == "problem_not_seen"
    asked = run.message("CheckPlan", 1)
    assert "Error:\nHEADER DID NOTHING" in asked and "Error:\nFIRST PAGE NEVER OPENED" not in asked


@pytest.mark.parametrize("second", [[CheckPlan(cannot_test="Not in the map.")], [_plan("open-footer")] * 2])
def test_a_correction_without_a_new_plan_keeps_the_first_result(repo: Path, second: list[CheckPlan]) -> None:
    run = _Run(repo, ["'join-email'"], plans=[_plan("open-hero"), *second], judged=[_judge("different_problem")])
    result = run.go()
    assert result.stop_reason == "different_problem" and result.opinion is not None
    assert "FAILED at 'see join-email'" in result.tried[0]
    assert result.not_tested_because, "the result also says why there was no second try"


def test_a_plan_with_an_invented_name_is_sent_back_and_never_runs(repo: Path) -> None:
    run = _Run(repo, [None], plans=[_plan("open-footer"), _plan("open-hero")])
    assert run.go().stop_reason == "problem_not_seen"
    assert "'open-footer' is not an element name in the feature map" in run.message("CheckPlan", 1)

    run = _Run(repo, [], plans=[_plan("open-footer"), _plan("open-footer")])
    result = run.go()
    assert result.stop_reason == "nothing_was_run" and "open-footer" in result.not_tested_because
    assert run.attempts == [] and run.state["status"] == RunStatus.NEEDS_A_PERSON


def test_nothing_runs_without_a_feature_map_or_feature(repo: Path) -> None:
    run = _Run(repo, [], plans=[CheckPlan(cannot_test="No billing page in the map.")])
    result = run.go()
    assert (result.stop_reason, result.not_tested_because) == ("nothing_was_run", "No billing page in the map.")

    (repo / "feature_map.md").unlink()
    run = _Run(repo, [])
    assert "no feature_map.md" in run.go().not_tested_because
    assert run.asked() == [] and run.state["status"] == RunStatus.NEEDS_A_PERSON


@pytest.mark.parametrize(
    ("file", "quote", "problem"),
    [
        ("src/App.js", "onClick={openDialog}", "is not in that file"),
        ("src/Missing.js", QUOTE, "not a source file"),
        ("../outside.js", QUOTE, "not a source file"),
        ("feature_map.md", "`join-dialog` opens", "not a source file"),
        ("src/App.js", ");", "too short"),
    ],
)
def test_a_file_without_a_real_quote_is_not_named(repo: Path, file: str, quote: str, problem: str) -> None:
    (repo.parent / "outside.js").write_text(QUOTE, encoding="utf-8")
    bad = [_suspected(file, quote), _suspected(file, quote)]
    run = _Run(repo, ["'join-dialog'"], plans=[_plan("open-hero")], judged=[_judge()], found=bad)
    result = run.go()
    assert (result.problem_seen, result.suspected_files, result.stop_reason) == (True, [], "code_not_found")
    assert run.asked().count("SuspectedCode") == 2, "asked again once, never more"
    sent = run.model.capture["structured_calls"][-1][1][-1].content
    assert file in sent and quote in sent and problem in sent


@pytest.mark.parametrize(
    ("target_rel", "kind"),
    [
        (".env", "file"),
        ("a/b/.env.local", "file"),
        (".env.example", "file"),
        (".dev.vars", "file"),
        (".git/config", "file"),
        ("node_modules/pkg/index.js", "file"),
        ("src/leak.js", "symlink_to_secret"),
        (".env", "symlink_to_source"),
        ("//.env", "double_slash_file"),
    ],
)
def test_denied_and_secret_paths_are_rejected(repo: Path, target_rel: str, kind: str) -> None:
    secret_quote = "API_SECRET=super-secret-value-123"
    if kind == "file":
        target = repo / target_rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(f"{secret_quote}\n", encoding="utf-8")
        quote = secret_quote
    elif kind == "double_slash_file":
        (repo / ".env").write_text(f"{secret_quote}\n", encoding="utf-8")
        quote = secret_quote
    elif kind == "symlink_to_secret":
        (repo / ".env").write_text(f"{secret_quote}\n", encoding="utf-8")
        (repo / target_rel).symlink_to("../.env")
        quote = secret_quote
    else:
        (repo / target_rel).symlink_to("src/App.js")
        quote = QUOTE

    bad = [_suspected(target_rel, quote), _suspected(target_rel, quote)]
    run = _Run(repo, ["'join-dialog'"], plans=[_plan("open-hero")], judged=[_judge()], found=bad)
    result = run.go()
    assert (result.problem_seen, result.suspected_files, result.stop_reason) == (True, [], "code_not_found")
    sent = run.model.capture["structured_calls"][-1][1][-1].content
    assert "not a source file" in sent
    assert "is not in that file" not in sent


def test_denied_path_existence_oracle_parity(repo: Path) -> None:
    (repo / ".env").write_text("REAL_SECRET=actual-secret-value-999\n", encoding="utf-8")
    wrong_quote = "WRONG_SECRET=not-present-value-000"

    run_env = _Run(
        repo, ["'join-dialog'"], plans=[_plan("open-hero")], judged=[_judge()],
        found=[_suspected(".env", wrong_quote), _suspected(".env", wrong_quote)],
    )
    run_missing = _Run(
        repo, ["'join-dialog'"], plans=[_plan("open-hero")], judged=[_judge()],
        found=[_suspected("src/Missing.js", wrong_quote), _suspected("src/Missing.js", wrong_quote)],
    )
    res_env, res_missing = run_env.go(), run_missing.go()
    assert (res_env.suspected_files, res_env.stop_reason) == ([], "code_not_found")
    assert (res_missing.suspected_files, res_missing.stop_reason) == ([], "code_not_found")

    env_msg = run_env.model.capture["structured_calls"][-1][1][-1].content.replace(".env", "<FILE>")
    missing_msg = run_missing.model.capture["structured_calls"][-1][1][-1].content.replace("src/Missing.js", "<FILE>")
    assert "not a source file" in env_msg
    assert "is not in that file" not in env_msg
    assert env_msg == missing_msg


@pytest.mark.parametrize(
    ("file_rel", "in_node_modules_parent"),
    [
        ("src/my.env.ts", False),
        ("src/.envrc", False),
        ("src/node_modules_helper.js", False),
        ("src/App.js", True),
    ],
)
def test_non_denied_source_paths_remain_accepted(
    tmp_path: Path, file_rel: str, in_node_modules_parent: bool
) -> None:
    repo = tmp_path / "node_modules" / "repo" if in_node_modules_parent else tmp_path / "repo"
    (repo / "src").mkdir(parents=True)
    (repo / "feature_map.md").write_text(MAP, encoding="utf-8")
    target = repo / file_rel
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(f"export const Hero = () => (\n  <button {QUOTE}>Join</button>\n);\n", encoding="utf-8")

    run = _Run(repo, ["'join-dialog'"], plans=[_plan("open-hero")], judged=[_judge()], found=[_suspected(file_rel, QUOTE)])
    result = run.go()
    assert (result.problem_seen, result.stop_reason, result.suspected_files) == (True, None, [file_rel])


def test_a_rejected_quote_is_explained_and_can_be_corrected(repo: Path) -> None:
    found = [_suspected(quote=");"), _suspected()]
    run = _Run(repo, ["'join-dialog'"], plans=[_plan("open-hero")], judged=[_judge()], found=found)
    result = run.go()
    assert (result.stop_reason, result.suspected_files) == (None, ["src/App.js"])
    # The rejected answer stays in the log, so a wrong rejection can be found later.
    assert '"quote": ");"' in run.log.read_text(encoding="utf-8")


@pytest.mark.parametrize("answer", [SuspectedCode(reason="Not found."), SuspectedCode(causes=_suspected().causes + _suspected(quote=");").causes)])
def test_the_ai_is_not_asked_again_without_a_reason(repo: Path, answer: SuspectedCode) -> None:
    run = _Run(repo, ["'join-dialog'"], plans=[_plan("open-hero")], judged=[_judge()], found=[answer])
    run.go()
    assert run.asked().count("SuspectedCode") == 1


def test_a_search_that_runs_out_of_steps_still_answers(repo: Path) -> None:
    run = _Run(repo, ["'join-dialog'"], plans=[_plan("open-hero")], judged=[_judge()], found=[_suspected()])
    run.model.loop_forever = True
    assert run.go().suspected_files == ["src/App.js"]
    sent = run.model.capture["structured_calls"][-1][1]
    answered = {m.tool_call_id for m in sent if m.type == "tool"}
    assert answered and all(c["id"] in answered for m in sent for c in getattr(m, "tool_calls", None) or [])


def test_a_model_error_ends_the_run_as_failed(repo: Path) -> None:
    run = _Run(repo, [], plans=[RuntimeError("model down")])
    with pytest.raises(RuntimeError, match="model down"):
        run.go()
    assert run.state["status"] == RunStatus.FAILED
    assert json.loads(run.log.read_text(encoding="utf-8").splitlines()[-1])["event"] == "stage_failed"
    with pytest.raises(RuntimeError, match=r"^Reproduce stage returned no structured CheckPlan\.$"):
        _Run(repo, [], plans=[None]).go()
    with pytest.raises(RuntimeError, match=r"^Classify stage returned no structured FailureOpinion\.$"):
        _Run(repo, ["'join-dialog'"], plans=[_plan("open-hero")], judged=[None]).go()
    run.state["summary"] = None
    with pytest.raises(ValueError, match="summary"):
        run.go()


def test_deepagents_permissions_block_secrets_writes_and_traversal(tmp_path: Path) -> None:
    """Deep Agents FilesystemPermission blocks .env, .dev.vars, node_modules, writes, and escapes."""
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "app.js").write_text("const promo = 'SAVE20';\n", encoding="utf-8")
    (tmp_path / "node_modules").mkdir()
    (tmp_path / "node_modules" / "lib.js").write_text("promo inside deps\n", encoding="utf-8")
    (tmp_path / ".env").write_text("OPENAI_API_KEY=secret-promo\n", encoding="utf-8")
    (tmp_path / ".dev.vars").write_text("DEV_SECRET=promo\n", encoding="utf-8")
    (tmp_path / "feature_map.md").write_text("# Map\n- Checkout: src/app.js", encoding="utf-8")

    assert "Checkout: src/app.js" in load_feature_map(tmp_path)
    assert load_feature_map(tmp_path / "src") == ""

    model = _FakeStage2Model(
        tool_replies=[
            AIMessage(
                content="",
                tool_calls=[
                    {"id": "1", "name": "read_file", "args": {"file_path": "/src/app.js"}},
                    {"id": "2", "name": "read_file", "args": {"file_path": "/.env"}},
                    {"id": "3", "name": "read_file", "args": {"file_path": "/.dev.vars"}},
                    {"id": "4", "name": "read_file", "args": {"file_path": "/node_modules/lib.js"}},
                    {"id": "5", "name": "read_file", "args": {"file_path": "/../outside.txt"}},
                    {"id": "6", "name": "write_file", "args": {"file_path": "/src/pwn.js", "content": "x"}},
                    {"id": "7", "name": "grep", "args": {"pattern": "promo"}},
                ],
            ),
            AIMessage(content="Done inspecting."),
        ],
    )
    agent = create_repo_agent(tmp_path, model, system_prompt="Inspect files.", read_only=True)
    result = agent.invoke({"messages": [{"role": "user", "content": "Check repo files"}]})
    by_id = {m.tool_call_id: str(m.content) for m in result["messages"] if m.type == "tool"}

    assert "SAVE20" in by_id["1"]
    assert "permission denied" in by_id["2"].lower()
    assert "permission denied" in by_id["3"].lower()
    assert "permission denied" in by_id["4"].lower()
    assert "traversal" in by_id["5"].lower()
    assert "permission denied" in by_id["6"].lower()
    assert not (tmp_path / "src" / "pwn.js").exists()
    assert "/src/app.js" in by_id["7"]
    assert ".env" not in by_id["7"]
    assert "node_modules" not in by_id["7"]


def test_code_search_cannot_exceed_limit_by_delegating(repo: Path) -> None:
    """Trying to call `task` cannot spawn a subagent or bypass the search step limit."""

    class _DelegatingModel(BaseChatModel):
        cap: int = 100
        calls: int = 0
        delegated: bool = False
        bound_tools: list[str] = []
        tool_errors: list[str] = []

        def _generate(
            self,
            messages: list[BaseMessage],
            stop: list[str] | None = None,
            run_manager: Any = None,
            **kwargs: Any,
        ) -> ChatResult:
            self.calls += 1
            for message in messages:
                if message.type == "tool":
                    text = str(message.content)
                    if text not in self.tool_errors:
                        self.tool_errors.append(text)
            if self.calls >= self.cap:
                return ChatResult(generations=[ChatGeneration(message=AIMessage(content="Hit test cap."))])
            if not self.delegated:
                self.delegated = True
                call = {
                    "id": "call-task-1",
                    "name": "task",
                    "args": {"description": "Search the whole repository", "subagent_type": "general-purpose"},
                }
            else:
                call = {"id": f"call-ls-{self.calls}", "name": "ls", "args": {"path": "/"}}
            return ChatResult(generations=[ChatGeneration(message=AIMessage(content="", tool_calls=[call]))])

        def bind_tools(self, tools: Any, **kwargs: Any) -> _DelegatingModel:
            self.bound_tools = [getattr(t, "name", str(t)) for t in tools]
            return self

        def with_structured_output(self, schema: type[Any], **kwargs: Any) -> Any:
            outputs = {CheckPlan: [_plan("open-hero")], FailureOpinion: [_judge()], SuspectedCode: [_suspected()]}

            class _Structured:
                def invoke(self, messages: list[Any]) -> Any:
                    return outputs[schema].pop(0)

            return _Structured()

        @property
        def _llm_type(self) -> str:
            return "fake-delegating"

    run = _Run(repo, ["'join-dialog'"])
    model = _DelegatingModel()
    run.model = model  # type: ignore[assignment]
    result = run.go()

    assert "task" not in model.bound_tools
    assert model.calls <= 11, f"expected search to stop within recursion_limit=22 (<=11 calls), got {model.calls}"
    assert any("not a valid tool" in err for err in model.tool_errors)
    assert result.suspected_files == ["src/App.js"]


def test_code_search_finds_cause_with_normal_filesystem_tools(repo: Path) -> None:
    """Normal read-only codebase inspection (ls, grep, read_file) still works without delegation."""
    run = _Run(repo, ["'join-dialog'"], plans=[_plan("open-hero")], judged=[_judge()], found=[_suspected()])
    run.model.tool_replies = [
        AIMessage(
            content="",
            tool_calls=[
                {"id": "t1", "name": "ls", "args": {"path": "/src"}},
                {"id": "t2", "name": "grep", "args": {"pattern": "onClick"}},
            ],
        ),
        AIMessage(
            content="",
            tool_calls=[{"id": "t3", "name": "read_file", "args": {"file_path": "/src/App.js"}}],
        ),
        AIMessage(content="Found the empty onClick handler in /src/App.js."),
    ]
    result = run.go()

    assert (result.problem_seen, result.stop_reason, result.suspected_files) == (True, None, ["src/App.js"])
    assert "task" not in run.model.capture["bound_tools"]
    assert "execute" not in run.model.capture["bound_tools"]
    sent_to_summary = run.model.capture["structured_calls"][-1][1]
    tool_outputs = {m.tool_call_id: str(m.content) for m in sent_to_summary if m.type == "tool"}
    assert "App.js" in tool_outputs["t1"]
    assert "/src/App.js" in tool_outputs["t2"]
    assert QUOTE in tool_outputs["t3"]


def test_create_repo_agent_bounds_recursion_limit_by_default(tmp_path: Path) -> None:
    """Direct invocation without an explicit config still has a tight step limit instead of 9,999."""

    class _CappedLoopModel(BaseChatModel):
        cap: int = 50
        calls: int = 0

        def _generate(
            self,
            messages: list[BaseMessage],
            stop: list[str] | None = None,
            run_manager: Any = None,
            **kwargs: Any,
        ) -> ChatResult:
            self.calls += 1
            if self.calls >= self.cap:
                return ChatResult(generations=[ChatGeneration(message=AIMessage(content="Hit cap."))])
            msg = AIMessage(content="", tool_calls=[{"id": f"ls-{self.calls}", "name": "ls", "args": {"path": "/"}}])
            return ChatResult(generations=[ChatGeneration(message=msg)])

        def bind_tools(self, tools: Any, **kwargs: Any) -> _CappedLoopModel:
            return self

        @property
        def _llm_type(self) -> str:
            return "fake-capped-loop"

    model = _CappedLoopModel()
    agent = create_repo_agent(tmp_path, model, system_prompt="Inspect.", read_only=True)
    with pytest.raises(GraphRecursionError):
        agent.invoke({"messages": [{"role": "user", "content": "Inspect the repo"}]})
    assert model.calls <= 11


def test_format_page_evidence_filters_hidden_controls_from_flagged_and_count() -> None:
    evidence_with_flagged = PageEvidence(
        page_url="http://localhost:3000/form",
        interactive_controls=[
            {"tag": "button", "name": "HiddenDisabled", "disabled": True, "visible": False},
            {"tag": "button", "name": "HiddenAriaDisabled", "aria_disabled": "true", "visible": False},
            {"tag": "input", "name": "HiddenAriaInvalid", "aria_invalid": "true", "visible": False},
            {"tag": "button", "name": "VisibleDisabled", "disabled": True, "visible": True},
            {"tag": "input", "name": "ImplicitVisibleInvalid", "aria_invalid": "true"},
        ],
    )
    formatted = _format_page_evidence(evidence_with_flagged)
    assert "HiddenDisabled" not in formatted
    assert "HiddenAriaDisabled" not in formatted
    assert "HiddenAriaInvalid" not in formatted
    assert "VisibleDisabled" in formatted
    assert "ImplicitVisibleInvalid" in formatted

    evidence_count_only = PageEvidence(
        page_url="http://localhost:3000/form",
        interactive_controls=[
            {"tag": "button", "name": "HiddenEnabled", "visible": False},
            {"tag": "button", "name": "HiddenDisabled", "disabled": True, "visible": False},
            {"tag": "button", "name": "VisibleEnabled", "visible": True},
            {"tag": "input", "name": "ImplicitVisible"},
        ],
    )
    formatted_count = _format_page_evidence(evidence_count_only)
    assert "disabled_or_invalid_controls:" not in formatted_count
    assert "interactive_controls_count: 2" in formatted_count


def test_format_page_evidence_filters_hidden_alerts() -> None:
    evidence = PageEvidence(
        page_url="http://localhost:3000/form",
        status_and_alerts=[
            {"role": "alert", "text": "HIDDEN_STALE_ERROR", "visible": False},
            {"role": "alert", "text": "VISIBLE_ACTIVE_ERROR", "visible": True},
            {"role": "status", "text": "IMPLICIT_VISIBLE_STATUS"},
        ],
    )
    formatted = _format_page_evidence(evidence)
    assert "HIDDEN_STALE_ERROR" not in formatted
    assert "VISIBLE_ACTIVE_ERROR" in formatted
    assert "IMPLICIT_VISIBLE_STATUS" in formatted


def test_a_number_too_large_for_json_reaches_the_judge_as_null() -> None:
    """A page can report 1e999. The judge's prompt must show null for it, as before, and never Infinity."""
    huge = json.loads("1e999")
    evidence = PageEvidence(
        interactive_controls=[{"name": "Pay", "disabled": True, "width": huge}],
        status_and_alerts=[{"role": "alert", "text": "Refused", "top": huge}],
        failed_requests=[{"url": "/a", "size": huge}],
        network_responses=[{"url": "/b", "status": 500, "length": huge}],
    )
    record = BrowserRecord(
        outcome=AttemptOutcome.ASSERTION_FAILED, exit_code=1, repro_script_path="r.py", artifacts_dir="a", page_evidence=evidence
    )
    way = Attempt(label="page", steps=["click pay"], failed_step=0, script="", record=record)
    summary = ReportSummary(is_bug_report=True, page="/", expected_behavior="", actual_behavior="", possible_failure="")
    prompt = str(build_failure_opinion_messages("system", "report", summary, "", [], way)[1].content)
    assert "Infinity" not in prompt
    for line in ('"width": null', '"top": null', '"size": null', '"length": null'):
        assert line in prompt


class _LocalFakeProviderServer:
    """Loopback-only HTTP server for testing real locked provider SDKs without external network."""

    def __init__(self, mode: str) -> None:
        self.mode = mode
        server_ref = self

        class _Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args: Any) -> None:
                pass

            def do_POST(self) -> None:
                length = int(self.headers.get("Content-Length", 0))
                raw_body = self.rfile.read(length) if length else b""
                if server_ref.mode == "drop":
                    self.connection.close()
                    return
                if server_ref.mode == "timeout":
                    time.sleep(0.45)
                    try:
                        self.connection.close()
                    except OSError:
                        pass
                    return
                if server_ref.mode == "empty_openai_structured":
                    req = json.loads(raw_body.decode("utf-8")) if raw_body else {}
                    is_structured = bool(req.get("response_format")) or any(
                        t.get("function", {}).get("name") in ("SuspectedCode", "CheckPlan", "FailureOpinion")
                        for t in (req.get("tools") or [])
                    )
                    content = "" if is_structured else "Finished inspecting repository."
                    body = json.dumps({
                        "id": "chatcmpl-fake",
                        "object": "chat.completion",
                        "created": 1,
                        "model": "gpt-4o-mini",
                        "choices": [{"index": 0, "message": {"role": "assistant", "content": content}, "finish_reason": "stop"}],
                        "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
                    }).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)

        self._server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        self.url = f"http://127.0.0.1:{self._server.server_address[1]}"
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()

    def close(self) -> None:
        self._server.shutdown()
        self._server.server_close()


@pytest.fixture
def loopback_only(monkeypatch: pytest.MonkeyPatch) -> None:
    """Block all external TCP sockets so real SDK tests can only reach 127.0.0.1."""
    orig_connect = socket.socket.connect

    def _guarded_connect(sock: socket.socket, address: Any) -> Any:
        if sock.family in (socket.AF_INET, socket.AF_INET6):
            host = address[0]
            assert host in ("127.0.0.1", "::1", "localhost"), f"Blocked external socket connect to {address!r}"
        return orig_connect(sock, address)

    monkeypatch.setattr(socket.socket, "connect", _guarded_connect)


def _wire_cli(
    monkeypatch: pytest.MonkeyPatch,
    model: Any,
    browser: Any,
    *,
    stage_models: dict[str, Any] | None = None,
) -> None:
    """Route cli.main to fake/local models and a fake browser without ever invoking Docker."""
    monkeypatch.setattr(docker_runner, "run_in_docker", lambda *a, **k: pytest.fail("Docker was called"))
    overrides = stage_models or {}

    def _pick(stage: Any, *args: Any, **kwargs: Any) -> Any:
        key = stage.value if hasattr(stage, "value") else str(stage)
        return overrides.get(key, model)

    for mod in (models, stage1_intent, reproduce, classify, investigate):
        monkeypatch.setattr(mod, "get_model", _pick)
    real_run_stage2 = stage2_repro.run_stage2
    monkeypatch.setattr(cli, "run_stage2", lambda *a, **k: real_run_stage2(*a, runner_fn=browser, **k))


def _real_provider_model(provider: str, url: str) -> Any:
    if provider == "openai":
        return ChatOpenAI(model="gpt-4o-mini", api_key="sk-fake-local-token-12345678", base_url=url, max_retries=0, timeout=0.1)
    if provider == "anthropic":
        return ChatAnthropic(
            model="claude-haiku-4-5", api_key="sk-ant-fake-local-12345678", anthropic_api_url=url, max_retries=0, timeout=0.1
        )
    if provider == "gemini":
        return ChatGoogleGenerativeAI(
            model="gemini-2.5-flash", google_api_key="fake-gemini-local-key", base_url=url, max_retries=0, timeout=0.1
        )
    raise ValueError(provider)


@pytest.mark.parametrize("provider", ["openai", "anthropic", "gemini"])
@pytest.mark.parametrize("mode", ["drop", "timeout"])
def test_cli_real_sdk_drop_and_timeout_preserve_seen_problem(
    repo: Path,
    loopback_only: None,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    provider: str,
    mode: str,
) -> None:
    server = _LocalFakeProviderServer(mode)
    try:
        run = _Run(repo, ["'join-dialog'"])
        summary = ReportSummary(page="/", expected_behavior="Form opens", actual_behavior="Nothing", possible_failure="?")
        scripted = _FakeStage2Model(
            structured_outputs={
                ReportSummary: [summary],
                CheckPlan: [_plan("open-hero")],
                FailureOpinion: [_judge()],
            },
        )
        _wire_cli(
            monkeypatch,
            scripted,
            run.browser,
            stage_models={"investigate": _real_provider_model(provider, server.url)},
        )
        log_path = repo.parent / f"sdk-{provider}-{mode}.jsonl"

        exit_code = cli.main([
            "--text", "Joining does not work",
            "--repo-path", str(repo),
            "--target-url", "http://site/",
            "--artifacts-dir", str(repo.parent / "art"),
            "--log-file", str(log_path),
        ])
    finally:
        server.close()

    stdout = capsys.readouterr().out
    assert exit_code == 1
    payload = json.loads(stdout)
    stage2 = payload["stage2"]
    assert stage2["problem_seen"] is True
    assert stage2["opinion"]["problem_match"] == "same_problem"
    assert stage2["opinion"]["evidence_summary"] == "Nothing opened"
    assert "FAILED at 'see join-dialog'" in stage2["tried"][0]
    assert stage2["stop_reason"] == "code_search_failed"
    assert stage2["status"] == "failed"
    assert stage2["stage_error"]["stage"] == "investigate"
    assert stage2["stage_error"]["error_type"]
    assert stage2["stage_error"]["error"]
    events = [(json.loads(line)["stage"], json.loads(line)["event"]) for line in log_path.read_text(encoding="utf-8").splitlines()]
    assert ("investigate", "stage_failed") in events
    assert ("run", "usage") in events


def test_cli_real_openai_empty_structured_output_preserves_seen_problem(
    repo: Path,
    loopback_only: None,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    server = _LocalFakeProviderServer("empty_openai_structured")
    try:
        run = _Run(repo, ["'join-dialog'"])
        summary = ReportSummary(page="/", expected_behavior="Form opens", actual_behavior="Nothing", possible_failure="?")
        scripted = _FakeStage2Model(
            structured_outputs={
                ReportSummary: [summary],
                CheckPlan: [_plan("open-hero")],
                FailureOpinion: [_judge()],
            },
        )
        _wire_cli(
            monkeypatch,
            scripted,
            run.browser,
            stage_models={"investigate": _real_provider_model("openai", server.url)},
        )
        exit_code = cli.main([
            "--text", "Joining does not work",
            "--repo-path", str(repo),
            "--target-url", "http://site/",
            "--artifacts-dir", str(repo.parent / "art"),
        ])
    finally:
        server.close()

    stdout = capsys.readouterr().out
    assert exit_code == 1
    stage2 = json.loads(stdout)["stage2"]
    assert stage2["problem_seen"] is True
    assert stage2["opinion"]["problem_match"] == "same_problem"
    assert stage2["stop_reason"] == "code_search_failed"
    assert stage2["status"] == "failed"
    assert stage2["stage_error"]["stage"] == "investigate"
    assert stage2["stage_error"]["error_type"] == "ValueError"


@pytest.mark.parametrize(
    ("search_reply", "summary_replies", "expected_type"),
    [
        (
            [ModelRateLimitError("429 Too Many Requests env=made-up-env-secret-999 token=sk-abcd1234efgh5678ijkl90")],
            [],
            "ModelRateLimitError",
        ),
        ([], [TimeoutError("upstream timed out env=made-up-env-secret-999")], "TimeoutError"),
        ([], [OutputParserException("bad json token=sk-abcd1234efgh5678ijkl90")], "OutputParserException"),
        ([], [None], "RuntimeError"),
    ],
    ids=["search_rate_limit", "summary_timeout", "summary_unparseable", "summary_empty"],
)
def test_cli_keeps_seen_problem_when_code_search_fails(
    repo: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    search_reply: list[Any],
    summary_replies: list[Any],
    expected_type: str,
) -> None:
    monkeypatch.setenv("MADE_UP_API_KEY", "made-up-env-secret-999")
    run = _Run(repo, ["'join-dialog'"])
    summary = ReportSummary(page="/", expected_behavior="Form opens", actual_behavior="Nothing", possible_failure="?")
    model = _FakeStage2Model(
        tool_replies=list(search_reply),
        structured_outputs={
            ReportSummary: [summary],
            CheckPlan: [_plan("open-hero")],
            FailureOpinion: [_judge()],
            SuspectedCode: list(summary_replies),
        },
    )
    _wire_cli(monkeypatch, model, run.browser)
    log_path = repo.parent / "cli-events.jsonl"

    exit_code = cli.main([
        "--text", "Joining does not work",
        "--repo-path", str(repo),
        "--target-url", "http://site/",
        "--artifacts-dir", str(repo.parent / "art"),
        "--log-file", str(log_path),
    ])

    captured = capsys.readouterr()
    stdout, stderr = captured.out, captured.err
    assert exit_code == 1
    assert "made-up-env-secret-999" not in stdout and "made-up-env-secret-999" not in stderr
    assert "sk-abcd1234efgh5678ijkl90" not in stdout and "sk-abcd1234efgh5678ijkl90" not in stderr
    assert "Traceback (most recent call last):" in stderr
    payload = json.loads(stdout)
    stage2 = payload["stage2"]
    assert stage2["problem_seen"] is True
    assert stage2["opinion"]["problem_match"] == "same_problem"
    assert stage2["opinion"]["evidence_summary"] == "Nothing opened"
    assert stage2["opinion_round"] == 1
    assert "FAILED at 'see join-dialog'" in stage2["tried"][0]
    assert stage2["repro_script_path"] and "attempt_1" in stage2["repro_script_path"]
    assert stage2["stop_reason"] == "code_search_failed"
    assert stage2["status"] == "failed"
    assert stage2["stage_error"]["stage"] == "investigate"
    assert stage2["stage_error"]["error_type"] == expected_type
    assert stage2["stage_error"]["error"]
    if summary_replies == [None]:
        assert stage2["stage_error"]["error"] == "Investigate stage returned no structured SuspectedCode."
    if "made-up-env-secret-999" in str(search_reply or summary_replies):
        assert "[hidden]" in stage2["stage_error"]["error"]

    log_raw = log_path.read_text(encoding="utf-8")
    assert "made-up-env-secret-999" not in log_raw
    assert "sk-abcd1234efgh5678ijkl90" not in log_raw
    records = [json.loads(line) for line in log_raw.splitlines()]
    failed = [r for r in records if r["stage"] == "investigate" and r["event"] == "stage_failed"]
    assert len(failed) == 1
    assert "Traceback (most recent call last):" in failed[0]["payload"]["traceback"]
    assert ("run", "usage") in [(r["stage"], r["event"]) for r in records]


@pytest.mark.parametrize(
    ("second_plans", "second_judged", "expected_stage", "expected_reason", "expect_second_round_tried"),
    [
        (
            [ModelRateLimitError("429 on second plan key=made-up-plan-secret-123")],
            [],
            "reproduce",
            "reproduce_failed",
            False,
        ),
        (
            [OutputParserException("bad plan")],
            [],
            "reproduce",
            "reproduce_failed",
            False,
        ),
        (
            [_plan("open-header")],
            [TimeoutError("classify timed out key=made-up-plan-secret-123")],
            "classify",
            "classify_failed",
            True,
        ),
    ],
    ids=["second_plan_rate_limit", "second_plan_unparseable", "second_classify_timeout"],
)
def test_cli_keeps_first_opinion_when_second_attempt_fails(
    repo: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    second_plans: list[Any],
    second_judged: list[Any],
    expected_stage: str,
    expected_reason: str,
    expect_second_round_tried: bool,
) -> None:
    monkeypatch.setenv("MADE_UP_PLAN_KEY", "made-up-plan-secret-123")
    run = _Run(repo, ["'join-email'", "'join-dialog'"])
    summary = ReportSummary(page="/", expected_behavior="Form opens", actual_behavior="Nothing", possible_failure="?")
    model = _FakeStage2Model(
        structured_outputs={
            ReportSummary: [summary],
            CheckPlan: [_plan("open-hero"), *second_plans],
            FailureOpinion: [_judge("different_problem", why="THE DRAWER WAS CLOSED"), *second_judged],
            SuspectedCode: [],
        },
    )
    _wire_cli(monkeypatch, model, run.browser)
    log_path = repo.parent / "cli-second.jsonl"

    exit_code = cli.main([
        "--text", "Joining does not work",
        "--repo-path", str(repo),
        "--target-url", "http://site/",
        "--artifacts-dir", str(repo.parent / "art"),
        "--log-file", str(log_path),
    ])

    captured = capsys.readouterr()
    stdout, stderr = captured.out, captured.err
    assert exit_code == 1
    assert "made-up-plan-secret-123" not in stdout and "made-up-plan-secret-123" not in stderr
    assert "Traceback (most recent call last):" in stderr
    payload = json.loads(stdout)
    stage2 = payload["stage2"]
    assert stage2["problem_seen"] is False
    assert stage2["opinion"]["problem_match"] == "different_problem"
    assert stage2["opinion"]["evidence_summary"] == "THE DRAWER WAS CLOSED"
    assert stage2["opinion_round"] == 1
    assert "FAILED at 'see join-email'" in stage2["tried"][0]
    assert stage2["repro_script_path"] and "attempt_1" in stage2["repro_script_path"]
    assert stage2["stop_reason"] == expected_reason
    assert stage2["status"] == "failed"
    assert stage2["stage_error"]["stage"] == expected_stage
    assert stage2["stage_error"]["error"]
    if expect_second_round_tried:
        assert "open-hero: FAILED at 'see join-email'" in stage2["rounds_tried"]["round_1"][0]
        assert "open-header: FAILED at 'see join-dialog'" in stage2["rounds_tried"]["round_2"][0]
    else:
        assert "rounds_tried" not in stage2


@pytest.mark.parametrize(
    ("env_error_kind", "exc_factory"),
    [
        ("runner_refused", lambda: RunnerError("Runner refused: busy key=made-up-runner-secret-42")),
        ("docker_timeout", lambda: subprocess.TimeoutExpired(["docker"], 30)),
        ("docker_oserror", lambda: OSError("Docker daemon unavailable key=made-up-runner-secret-42")),
    ],
    ids=["runner_refused", "docker_timeout", "docker_oserror"],
)
def test_cli_second_round_browser_env_error_keeps_first_opinion(
    repo: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    env_error_kind: str,
    exc_factory: Any,
) -> None:
    monkeypatch.setenv("MADE_UP_RUNNER_KEY", "made-up-runner-secret-42")
    run = _Run(repo, ["'join-email'"])
    summary = ReportSummary(page="/", expected_behavior="Form opens", actual_behavior="Nothing", possible_failure="?")
    model = _FakeStage2Model(
        structured_outputs={
            ReportSummary: [summary],
            CheckPlan: [_plan("open-hero"), _plan("open-header")],
            FailureOpinion: [_judge("different_problem", why="THE DRAWER WAS CLOSED")],
            SuspectedCode: [],
        },
    )
    real_run_in_docker = docker_runner.run_in_docker

    def _browser(target_url: str, attempt_dir: Path, script: Any) -> BrowserRecord:
        if attempt_dir.name == "attempt_1":
            return run.browser(target_url, attempt_dir, script)
        if env_error_kind == "runner_refused":
            monkeypatch.setenv("BF_RUNNER_SOCKET", "/tmp/fake.sock")
            monkeypatch.setenv("BF_TARGET_URL", target_url)
            monkeypatch.setattr(docker_runner, "request", lambda *a, **k: (_ for _ in ()).throw(exc_factory()))
            return real_run_in_docker(target_url, attempt_dir, script)
        monkeypatch.delenv("BF_RUNNER_SOCKET", raising=False)
        return real_run_in_docker(
            target_url, attempt_dir, script, run_cmd=lambda *a, **k: (_ for _ in ()).throw(exc_factory())
        )

    _wire_cli(monkeypatch, model, _browser)
    log_path = repo.parent / f"env-{env_error_kind}.jsonl"

    exit_code = cli.main([
        "--text", "Joining does not work",
        "--repo-path", str(repo),
        "--target-url", "http://site/",
        "--artifacts-dir", str(repo.parent / "art"),
        "--log-file", str(log_path),
    ])

    captured = capsys.readouterr()
    stdout, stderr = captured.out, captured.err
    assert exit_code == 1
    assert "made-up-runner-secret-42" not in stdout and "made-up-runner-secret-42" not in stderr
    assert "Stage reproduce failed:" in stderr
    stage2 = json.loads(stdout)["stage2"]
    assert stage2["problem_seen"] is False
    assert stage2["opinion"]["problem_match"] == "different_problem"
    assert stage2["opinion"]["evidence_summary"] == "THE DRAWER WAS CLOSED"
    assert stage2["opinion_round"] == 1
    assert "FAILED at 'see join-email'" in stage2["tried"][0]
    assert stage2["repro_script_path"] and "attempt_1" in stage2["repro_script_path"]
    assert "open-hero: FAILED at 'see join-email'" in stage2["rounds_tried"]["round_1"][0]
    assert "open-header: could not be tried" in stage2["rounds_tried"]["round_2"][0]
    assert stage2["stop_reason"] == "reproduce_failed"
    assert stage2["status"] == "failed"
    assert stage2["stage_error"]["stage"] == "reproduce"
    assert stage2["stage_error"]["error"]
    log_raw = log_path.read_text(encoding="utf-8")
    assert "made-up-runner-secret-42" not in log_raw
    records = [json.loads(line) for line in log_raw.splitlines()]
    # Attempt 1 completed, Attempt 2 recorded one truthful stage_failed (never both completed and failed).
    repro_events = [r["event"] for r in records if r["stage"] == "reproduce"]
    assert repro_events == ["stage_started", "stage_completed", "stage_started", "stage_failed"]
    assert ("run", "usage") in [(r["stage"], r["event"]) for r in records]


def test_round2_seen_problem_code_search_failure_shows_both_rounds(
    repo: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    run = _Run(repo, ["'join-email'", "'join-dialog'"])
    summary = ReportSummary(page="/", expected_behavior="Form opens", actual_behavior="Nothing", possible_failure="?")
    model = _FakeStage2Model(
        structured_outputs={
            ReportSummary: [summary],
            CheckPlan: [_plan("open-hero"), _plan("open-header")],
            FailureOpinion: [
                _judge("different_problem", why="THE DRAWER WAS CLOSED"),
                _judge("same_problem", why="Dialog stayed closed"),
            ],
            SuspectedCode: [TimeoutError("code search timed out")],
        },
    )
    _wire_cli(monkeypatch, model, run.browser)

    exit_code = cli.main([
        "--text", "Joining does not work",
        "--repo-path", str(repo),
        "--target-url", "http://site/",
        "--artifacts-dir", str(repo.parent / "art"),
    ])

    captured = capsys.readouterr()
    assert exit_code == 1
    assert "Traceback (most recent call last):" in captured.err
    stage2 = json.loads(captured.out)["stage2"]
    assert stage2["problem_seen"] is True
    assert stage2["opinion_round"] == 2
    assert stage2["opinion"]["problem_match"] == "same_problem"
    assert stage2["repro_script_path"] and "attempt_2" in stage2["repro_script_path"]
    assert "open-hero: FAILED at 'see join-email'" in stage2["rounds_tried"]["round_1"][0]
    assert "open-header: FAILED at 'see join-dialog'" in stage2["rounds_tried"]["round_2"][0]
    assert stage2["stop_reason"] == "code_search_failed"
    assert stage2["status"] == "failed"


def test_round2_cannot_test_keeps_opinion_round_1(repo: Path) -> None:
    base_keys = {
        "opinion", "suspected_code", "not_tested_because", "tried", "repro_script_path",
        "suspected_files", "problem_seen", "stop_reason", "status",
    }
    run = _Run(
        repo,
        ["'join-email'"],
        plans=[_plan("open-hero"), CheckPlan(cannot_test="Not in the map.")],
        judged=[_judge("different_problem")],
    )
    result = run.go()
    assert result.opinion_round == 1
    dumped = result.model_dump(mode="json")
    assert set(dumped.keys()) == base_keys
    assert dumped["stop_reason"] == "different_problem"


def test_failures_before_first_opinion_behave_as_at_base(repo: Path) -> None:
    # First classify failure (no opinion yet) propagates as at base.
    run_cls = _Run(
        repo,
        ["'join-dialog'"],
        plans=[_plan("open-hero")],
        judged=[ModelRateLimitError("429 during first classify")],
    )
    with pytest.raises(ModelRateLimitError, match="429 during first classify"):
        run_cls.go()
    assert run_cls.state["status"] == RunStatus.FAILED

    # Round-2 failure after SCRIPT_ERROR in round 1 (still no opinion) propagates as at base.
    run_script_err = _Run(
        repo,
        [".click()"],
        plans=[_plan("open-hero"), TimeoutError("second plan timed out")],
    )
    run_script_err.kind, run_script_err.error = 2, "strict mode violation: resolved to 2 elements"
    with pytest.raises(TimeoutError, match="second plan timed out"):
        run_script_err.go()
    assert run_script_err.state["status"] == RunStatus.FAILED


@pytest.mark.parametrize("bad_path", ["src/app\x00.js", "a" * 300], ids=["nul_byte", "too_long"])
def test_invented_invalid_file_path_is_treated_as_bad_quote(repo: Path, bad_path: str) -> None:
    run = _Run(
        repo,
        ["'join-dialog'"],
        plans=[_plan("open-hero")],
        judged=[_judge()],
        found=[_suspected(bad_path, QUOTE), _suspected()],
    )
    result = run.go()
    assert (result.problem_seen, result.stop_reason, result.suspected_files) == (True, None, ["src/App.js"])

    run_unfixed = _Run(
        repo,
        ["'join-dialog'"],
        plans=[_plan("open-hero")],
        judged=[_judge()],
        found=[_suspected(bad_path, QUOTE), _suspected(bad_path, QUOTE)],
    )
    unfixed = run_unfixed.go()
    assert (unfixed.problem_seen, unfixed.stop_reason, unfixed.suspected_files) == (True, "code_not_found", [])


def test_successful_output_matches_base_keys(repo: Path) -> None:
    base_keys = {
        "opinion", "suspected_code", "not_tested_because", "tried", "repro_script_path",
        "suspected_files", "problem_seen", "stop_reason", "status",
    }
    ok_run = _Run(repo, ["'join-dialog'"], plans=[_plan("open-hero")], judged=[_judge()], found=[_suspected()])
    ok_data = ok_run.go().model_dump(mode="json")
    assert set(ok_data.keys()) == base_keys

    pass_run = _Run(repo, [None], plans=[_plan("open-hero")])
    pass_data = pass_run.go().model_dump(mode="json")
    assert set(pass_data.keys()) == base_keys


def test_empty_structured_output_does_not_multiply_call_counts(repo: Path) -> None:
    run = _Run(repo, ["'join-dialog'"], plans=[_plan("open-hero")], judged=[_judge()], found=[None])
    result = run.go()
    assert result.problem_seen is True and result.stop_reason == "code_search_failed"
    assert run.asked().count("SuspectedCode") == 1


@pytest.mark.parametrize(
    ("exc_factory", "expected_type"),
    [
        (lambda: KeyboardInterrupt(), KeyboardInterrupt),
        (lambda: SystemExit(2), SystemExit),
        (lambda: BaseExceptionGroup("interrupt-group", [ValueError("v"), KeyboardInterrupt()]), BaseExceptionGroup),
        (lambda: BaseExceptionGroup("exit-group", [RuntimeError("r"), SystemExit(3)]), BaseExceptionGroup),
    ],
    ids=["KeyboardInterrupt", "SystemExit", "BaseExceptionGroup_KeyboardInterrupt", "BaseExceptionGroup_SystemExit"],
)
def test_keyboard_interrupt_and_system_exit_always_pass_through(
    repo: Path, exc_factory: Any, expected_type: type[BaseException]
) -> None:
    run_inv = _Run(repo, ["'join-dialog'"], plans=[_plan("open-hero")], judged=[_judge()], found=[exc_factory()])
    with pytest.raises(expected_type):
        run_inv.go()

    run_second = _Run(
        repo, ["'join-email'"], plans=[_plan("open-hero"), exc_factory()], judged=[_judge("different_problem")]
    )
    with pytest.raises(expected_type):
        run_second.go()


def test_internal_bugs_causes_and_groups_keep_evidence_and_show_redacted_traceback(
    repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("INTERNAL_BUG_SECRET", "made-up-traceback-secret-888")

    # 1. Bug in our own code with chained __cause__ containing a secret during code search:
    # keeps the seen problem, exits 1, and emits full redacted traceback to stderr and event log.
    def _buggy_compactor(*args: Any, **kwargs: Any) -> Any:
        try:
            raise ValueError("inner cause made-up-traceback-secret-888")
        except ValueError as inner:
            raise TypeError("compactor bug") from inner

    monkeypatch.setattr(investigate, "_compact_messages_for_summary", _buggy_compactor)
    run = _Run(repo, ["'join-dialog'"])
    summary = ReportSummary(page="/", expected_behavior="Form opens", actual_behavior="Nothing", possible_failure="?")
    model = _FakeStage2Model(
        structured_outputs={ReportSummary: [summary], CheckPlan: [_plan("open-hero")], FailureOpinion: [_judge()], SuspectedCode: [_suspected()]},
    )
    _wire_cli(monkeypatch, model, run.browser)
    log_path = repo.parent / "internal-bug.jsonl"

    exit_code = cli.main([
        "--text", "Joining does not work",
        "--repo-path", str(repo),
        "--target-url", "http://site/",
        "--artifacts-dir", str(repo.parent / "art"),
        "--log-file", str(log_path),
    ])
    captured = capsys.readouterr()
    assert exit_code == 1
    assert "made-up-traceback-secret-888" not in captured.out
    assert "made-up-traceback-secret-888" not in captured.err
    assert "_buggy_compactor" in captured.err and "inner cause [hidden]" in captured.err and "compactor bug" in captured.err
    stage2 = json.loads(captured.out)["stage2"]
    assert stage2["problem_seen"] is True
    assert stage2["stop_reason"] == "code_search_failed"
    assert stage2["status"] == "failed"
    assert stage2["stage_error"]["error_type"] == "TypeError"
    log_raw = log_path.read_text(encoding="utf-8")
    assert "made-up-traceback-secret-888" not in log_raw
    assert "_buggy_compactor" in log_raw and "inner cause [hidden]" in log_raw
    monkeypatch.undo()
    monkeypatch.setenv("INTERNAL_BUG_SECRET", "made-up-traceback-secret-888")

    # 2. ExceptionGroup in second-round planning keeps round-1 opinion and logs all sub-exceptions redacted.
    def _raise_group(*args: Any, **kwargs: Any) -> Any:
        raise ExceptionGroup(
            "multi-fail",
            [KeyError("sub-key made-up-traceback-secret-888"), ValueError("sub-val")],
        )

    real_plan_problem = reproduce.plan_problem
    calls = {"n": 0}

    def _buggy_second_plan_problem(*args: Any, **kwargs: Any) -> str | None:
        calls["n"] += 1
        if calls["n"] == 2:
            _raise_group()
        return real_plan_problem(*args, **kwargs)

    monkeypatch.setattr(reproduce, "plan_problem", _buggy_second_plan_problem)
    run_group = _Run(
        repo, ["'join-email'"], plans=[_plan("open-hero"), _plan("open-header")], judged=[_judge("different_problem")]
    )
    res_group = run_group.go()
    err_group = capsys.readouterr().err
    assert res_group.opinion is not None and res_group.opinion_round == 1
    assert res_group.stop_reason == "reproduce_failed" and res_group.status == RunStatus.FAILED
    assert "made-up-traceback-secret-888" not in err_group
    assert "ExceptionGroup" in err_group and "sub-key [hidden]" in err_group and "sub-val" in err_group
    group_log = run_group.log.read_text(encoding="utf-8")
    assert "made-up-traceback-secret-888" not in group_log
    assert "ExceptionGroup" in group_log and "sub-key [hidden]" in group_log
    monkeypatch.undo()

    # 3. Bug inside an agent tool keeps the seen problem and shows the tool's traceback on stderr and in the log.
    @tool
    def broken_repo_tool(path: str) -> str:
        """Broken tool simulating a bug inside an agent tool."""
        raise RuntimeError("agent tool exploded")

    from deepagents import create_deep_agent

    def _agent_with_broken_tool(root: Path, llm: Any, *, system_prompt: str, **kwargs: Any) -> Any:
        return create_deep_agent(model=llm, tools=[broken_repo_tool], system_prompt=system_prompt)

    monkeypatch.setattr(investigate, "create_repo_agent", _agent_with_broken_tool)
    run_tool = _Run(repo, ["'join-dialog'"], plans=[_plan("open-hero")], judged=[_judge()], found=[_suspected()])
    run_tool.model.tool_replies = [
        AIMessage(content="", tool_calls=[{"id": "t1", "name": "broken_repo_tool", "args": {"path": "/"}}]),
        AIMessage(content="done"),
    ]
    res_tool = run_tool.go()
    err_tool = capsys.readouterr().err
    assert res_tool.problem_seen is True and res_tool.stop_reason == "code_search_failed"
    assert res_tool.status == RunStatus.FAILED
    assert "broken_repo_tool" in err_tool and "agent tool exploded" in err_tool
    assert "broken_repo_tool" in run_tool.log.read_text(encoding="utf-8")


@pytest.mark.parametrize("code_search_fails", [True, False], ids=["code_search_fails", "succeeds"])
@pytest.mark.parametrize("hazard", ["unwritable_log", "closed_stderr", "broken_stderr_pipe"])
def test_cli_reporting_hazards_never_lose_result(
    repo: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    code_search_fails: bool,
    hazard: str,
) -> None:
    run = _Run(repo, ["'join-dialog'"])
    summary = ReportSummary(page="/", expected_behavior="Form opens", actual_behavior="Nothing", possible_failure="?")
    model = _FakeStage2Model(
        structured_outputs={
            ReportSummary: [summary],
            CheckPlan: [_plan("open-hero")],
            FailureOpinion: [_judge()],
            SuspectedCode: [TimeoutError("code search timed out")] if code_search_fails else [_suspected()],
        },
    )
    _wire_cli(monkeypatch, model, run.browser)

    log_path = repo.parent / "events.jsonl"
    cleanup_stream: Any = None
    if hazard == "unwritable_log":
        # A path whose parent is an existing regular file is unwritable even as root.
        blocker = repo.parent / "not-a-dir"
        blocker.write_text("file", encoding="utf-8")
        log_path = blocker / "events.jsonl"
    elif hazard == "closed_stderr":
        closed = (repo.parent / "closed.err").open("w", encoding="utf-8")
        closed.close()
        monkeypatch.setattr(sys, "stderr", closed)
    elif hazard == "broken_stderr_pipe":
        r_fd, w_fd = os.pipe()
        os.close(r_fd)
        cleanup_stream = os.fdopen(w_fd, "w", buffering=1, encoding="utf-8")
        monkeypatch.setattr(sys, "stderr", cleanup_stream)

    try:
        exit_code = cli.main([
            "--text", "Joining does not work",
            "--repo-path", str(repo),
            "--target-url", "http://site/",
            "--artifacts-dir", str(repo.parent / "art"),
            "--log-file", str(log_path),
        ])
    finally:
        if cleanup_stream is not None:
            try:
                cleanup_stream.close()
            except OSError:
                pass

    captured = capsys.readouterr()
    stage2 = json.loads(captured.out)["stage2"]
    assert stage2["problem_seen"] is True
    assert stage2["opinion"]["problem_match"] == "same_problem"
    if code_search_fails:
        assert exit_code == 1
        assert stage2["stop_reason"] == "code_search_failed"
        assert stage2["status"] == "failed"
    else:
        assert exit_code == 0
        assert stage2["stop_reason"] is None
        assert stage2["suspected_files"] == ["src/App.js"]
        assert stage2["status"] == "complete"
    if hazard == "unwritable_log":
        assert "Warning: could not write event log" in captured.err


def test_cli_broken_exception_str_and_lone_surrogate_still_print_json(
    repo: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    class _BadStrError(Exception):
        def __str__(self) -> str:
            raise RuntimeError("str exploded")

    run = _Run(repo, ["'join-dialog'"])
    summary = ReportSummary(page="/", expected_behavior="Form opens", actual_behavior="Nothing", possible_failure="?")
    model = _FakeStage2Model(
        structured_outputs={
            ReportSummary: [summary],
            CheckPlan: [_plan("open-hero")],
            FailureOpinion: [_judge()],
            SuspectedCode: [_BadStrError()],
        },
    )
    _wire_cli(monkeypatch, model, run.browser)
    exit_code = cli.main([
        "--text", "Joining does not work",
        "--repo-path", str(repo),
        "--target-url", "http://site/",
        "--artifacts-dir", str(repo.parent / "art"),
    ])
    captured = capsys.readouterr()
    assert exit_code == 1
    stage2 = json.loads(captured.out)["stage2"]
    assert stage2["problem_seen"] is True
    assert stage2["stop_reason"] == "code_search_failed"
    assert stage2["stage_error"]["error_type"] == "_BadStrError"
    assert "_BadStrError" in captured.err

    # Lone surrogate in Stage 2 failure error still prints valid JSON.
    run2 = _Run(repo, ["'join-dialog'"])
    model2 = _FakeStage2Model(
        structured_outputs={
            ReportSummary: [summary],
            CheckPlan: [_plan("open-hero")],
            FailureOpinion: [_judge()],
            SuspectedCode: [RuntimeError("bad \ud800 char")],
        },
    )
    _wire_cli(monkeypatch, model2, run2.browser)
    exit_code2 = cli.main([
        "--text", "Joining does not work",
        "--repo-path", str(repo),
        "--target-url", "http://site/",
        "--artifacts-dir", str(repo.parent / "art2"),
    ])
    out2 = capsys.readouterr().out
    assert exit_code2 == 1
    assert json.loads(out2)["stage2"]["problem_seen"] is True


def test_cli_stage1_only_preserves_raw_non_ascii_and_survives_lone_surrogate(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from src.orchestrator.gates import ReadingResult

    summary = ReportSummary(
        page="/café",
        expected_behavior="Öffnet Menü — sofort",
        actual_behavior="Nichts passiert (日本語)",
        possible_failure="Bouton cassé",
        missing_info=["Étape 1"],
    )
    model = _FakeStage2Model(structured_outputs={ReportSummary: [summary]})
    monkeypatch.setattr(stage1_intent, "get_model", lambda *a, **k: model)

    exit_code = cli.main(["--text", "Le bouton café est cassé"])
    out = capsys.readouterr().out
    assert exit_code == 0
    assert out == ReadingResult(summary=summary).model_dump_json(indent=2) + "\n"

    surrogate_summary = ReportSummary(
        page="/café",
        expected_behavior="ok",
        actual_behavior="bad \ud800 text",
        possible_failure="x",
    )
    model_surr = _FakeStage2Model(structured_outputs={ReportSummary: [surrogate_summary]})
    monkeypatch.setattr(stage1_intent, "get_model", lambda *a, **k: model_surr)
    assert cli.main(["--text", "broken"]) == 0
    assert "/café" in capsys.readouterr().out


def test_cli_output_byte_identical_json_for_stage1_and_stage2(
    repo: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Stage 1 stop preserves ensure_ascii=False and Stage 2 completion preserves ensure_ascii=True."""
    from pydantic import ValidationError
    from src.orchestrator.gates import ReadingResult

    summary = ReportSummary(
        page="/café",
        expected_behavior="Öffnet Menü — sofort",
        actual_behavior="Nichts passiert (日本語)",
        possible_failure="Bouton cassé",
        missing_info=["Étape 1"],
    )
    expected_stage1 = ReadingResult(summary=summary)

    # 1. Stage 1 stop (no --repo-path): raw UTF-8 preserved (ensure_ascii=False).
    stage1_model = _FakeStage2Model(structured_outputs={ReportSummary: [summary]})
    monkeypatch.setattr(stage1_intent, "get_model", lambda *a, **k: stage1_model)
    assert cli.main(["--text", "Le bouton café est cassé"]) == 0
    stage1_stdout = capsys.readouterr().out
    expected_stage1_json = json.dumps(expected_stage1.model_dump(mode="json"), indent=2, ensure_ascii=False)
    assert stage1_stdout == expected_stage1_json + "\n"
    assert "/café" in stage1_stdout and "日本語" in stage1_stdout and r"\u00e9" not in stage1_stdout
    assert cli.format_cli_output(cli.Stage1Output(stage1=expected_stage1)) == expected_stage1_json

    # 2. Stage 2 completion: default ensure_ascii=True escapes non-ASCII identically to origin/main.
    run = _Run(repo, ["'join-dialog'"])
    opinion = _judge(why="Menü öffnet nicht — 日本語")
    stage2_model = _FakeStage2Model(
        structured_outputs={
            ReportSummary: [summary],
            CheckPlan: [_plan("open-hero")],
            FailureOpinion: [opinion],
            SuspectedCode: [_suspected()],
        },
    )
    _wire_cli(monkeypatch, stage2_model, run.browser)
    fixed_run_id = "fixedrun1234"
    monkeypatch.setattr(
        cli,
        "create_initial_state",
        lambda report, run_id=None: create_initial_state(report, run_id=fixed_run_id),
    )

    exit_code = cli.main([
        "--text", "Le bouton café est cassé",
        "--repo-path", str(repo),
        "--target-url", "http://site/",
        "--artifacts-dir", str(repo.parent / "art"),
    ])
    stage2_stdout = capsys.readouterr().out
    assert exit_code == 0

    expected_suspected = _suspected().model_dump(mode="json")
    expected_stage2 = {
        "opinion": opinion.model_dump(mode="json"),
        "suspected_code": expected_suspected,
        "not_tested_because": "",
        "tried": [
            "open-hero: FAILED at 'see join-dialog'. Steps that worked before it: click open-hero",
        ],
        "repro_script_path": str(repo.parent / "art" / fixed_run_id / "attempt_1" / "check.json"),
        "suspected_files": ["src/App.js"],
        "problem_seen": True,
        "stop_reason": None,
        "status": "complete",
    }
    expected_stage2_json = json.dumps(
        {
            "run_id": fixed_run_id,
            "stage1": expected_stage1.model_dump(mode="json"),
            "stage2": expected_stage2,
        },
        indent=2,
    )
    assert stage2_stdout == expected_stage2_json + "\n"
    assert r"\u00e9" in stage2_stdout and r"\u65e5" in stage2_stdout
    assert "café" not in stage2_stdout and "日本語" not in stage2_stdout

    # Typed output models are frozen and forbid extra fields.
    stage1_out = cli.Stage1Output(stage1=expected_stage1)
    with pytest.raises(ValidationError):
        stage1_out.stage1 = expected_stage1  # type: ignore[misc]
    with pytest.raises(ValidationError):
        cli.Stage1Output(stage1=expected_stage1, extra_field=1)  # type: ignore[call-arg]
    with pytest.raises(ValidationError):
        cli.Stage2Output(run_id=fixed_run_id, stage1=expected_stage1, stage2=RunResult(), extra_field=1)  # type: ignore[call-arg]


def test_round1_attempts_remain_intact_when_round2_raises_and_numbering_continues(repo: Path) -> None:
    """Completed round-1 Attempt objects stay in state['attempts'] when round 2 raises, and numbering continues."""
    # Case 1: Round-2 planning raises after two round-1 attempts completed.
    run_plan_err = _Run(
        repo,
        ["'join-email'", None],
        plans=[_plan("open-hero", "open-header"), RuntimeError("round 2 planner exploded")],
        judged=[_judge("different_problem", why="wrong drawer")],
    )
    res_plan_err = run_plan_err.go()
    assert res_plan_err.stop_reason == "reproduce_failed"
    assert res_plan_err.status == RunStatus.FAILED
    assert len(run_plan_err.state["attempts"]) == 2
    assert all(isinstance(attempt, Attempt) for attempt in run_plan_err.state["attempts"])
    assert [a.label for a in run_plan_err.state["attempts"]] == ["open-hero", "open-header"]
    assert [a.record.attempt for a in run_plan_err.state["attempts"]] == [1, 2]

    # Case 2: Round-2 browser runner raises on attempt_3; round-1 attempts stay intact and numbering continued at 3.
    seen_attempt_dirs: list[str] = []
    run_browser_err = _Run(
        repo,
        ["'join-email'", None],
        plans=[_plan("open-hero", "open-header"), _plan("open-header")],
        judged=[_judge("different_problem", why="wrong drawer")],
    )
    orig_browser = run_browser_err.browser

    def _fail_on_attempt_3(target_url: str, attempt_dir: Path, check: CheckSpec) -> BrowserRecord:
        seen_attempt_dirs.append(attempt_dir.name)
        if attempt_dir.name == "attempt_3":
            raise RuntimeError("round 2 browser crashed")
        return orig_browser(target_url, attempt_dir, check)

    run_browser_err.browser = _fail_on_attempt_3
    res_browser_err = run_browser_err.go()
    assert res_browser_err.stop_reason == "reproduce_failed"
    assert seen_attempt_dirs == ["attempt_1", "attempt_2", "attempt_3"]
    assert [a.record.attempt for a in run_browser_err.state["attempts"]] == [1, 2]
    assert [a.label for a in run_browser_err.state["attempts"]] == ["open-hero", "open-header"]

    # Case 3: Round-2 reproduce succeeds as attempt_3, then round-2 classify raises; all 3 Attempts stay in state.
    run_classify_err = _Run(
        repo,
        ["'join-email'", None, "'join-dialog'"],
        plans=[_plan("open-hero", "open-header"), _plan("open-header")],
        judged=[_judge("different_problem", why="wrong drawer"), TimeoutError("round 2 classify timed out")],
    )
    res_classify_err = run_classify_err.go()
    assert res_classify_err.stop_reason == "classify_failed"
    assert [a.record.attempt for a in run_classify_err.state["attempts"]] == [1, 2, 3]
    assert [a.label for a in run_classify_err.state["attempts"]] == ["open-hero", "open-header", "open-header"]
    assert all(isinstance(attempt, Attempt) for attempt in run_classify_err.state["attempts"])

    # Case 4: Round-1 had SCRIPT_ERROR (no opinion yet) and round-2 raises (unhandled); round-1 Attempt remains intact.
    run_script_err = _Run(
        repo,
        [".click()"],
        plans=[_plan("open-hero"), TimeoutError("round 2 plan timed out")],
    )
    run_script_err.kind, run_script_err.error = 2, "strict mode violation: resolved to 2 elements"
    with pytest.raises(TimeoutError, match="round 2 plan timed out"):
        run_script_err.go()
    assert [a.record.attempt for a in run_script_err.state["attempts"]] == [1]
    assert all(isinstance(attempt, Attempt) for attempt in run_script_err.state["attempts"])
