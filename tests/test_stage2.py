"""Unit tests for Stage 2: plan the steps, try the page, judge a failed step, and find its code."""

from __future__ import annotations

import json
import threading
import time
from pathlib import Path
from typing import Any

import pytest
from langchain_core.exceptions import ModelRateLimitError, OutputParserException
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from pydantic import ValidationError

from src.orchestrator import classify, cli, investigate, models, reproduce, stage1_intent, stage2_repro
from src.orchestrator.event_logger import EventLogger
from src.orchestrator.gates import Stage2Result
from src.orchestrator.repo_agent import create_repo_agent, load_feature_map
from src.orchestrator.schemas import BugIntent, BugReportInput, RunStatus
from src.orchestrator.stage1_intent import run_stage1
from src.orchestrator.stage2_prompts import _format_page_evidence
from src.orchestrator.stage2_repro import run_stage2
from src.sandbox import docker_runner
from src.orchestrator.stage2_schemas import (
    CodeCause,
    CodeQuote,
    DiagnosticReport,
    PagePlan,
    Step,
    TriageTag,
    WayIn,
)
from src.orchestrator.state import SharedState, create_initial_state
from src.sandbox.results import PageEvidence, ReproOutcome, ReproProof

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


def _plan(*names: str) -> PagePlan:
    return PagePlan(ways_in=[_way(name) for name in names], then=[Step(action="see", name="join-email")])


def _judge(match: str = "same_failure", tag: TriageTag = TriageTag.UI_FUNCTIONAL, why: str = "Nothing opened") -> DiagnosticReport:
    return DiagnosticReport(proof_match=match, triage_tag=tag, confidence=0.9, evidence_summary=why)


def _cause(file: str = "src/App.js", quote: str = QUOTE) -> CodeCause:
    return CodeCause(causes=[CodeQuote(file=file, quote=quote, why="The click does nothing.")])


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
            PagePlan: answers.get("plans", []), DiagnosticReport: answers.get("judged", []), CodeCause: answers.get("found", []),
        })
        self.state: SharedState = create_initial_state(BugReportInput(text="Joining does not work"), run_id="run-1")
        self.state["intent"] = BugIntent(page="/", expected_behavior="Form opens", actual_behavior="Nothing", possible_failure="?")
        self.log = repo.parent / "log.jsonl"

    def browser(self, target_url: str, attempt_dir: Path, script: str) -> ReproProof:
        text = self.fails_at[len(self.attempts)]
        self.attempts.append(attempt_dir.name)
        lines = script.splitlines()
        line = next((n for n, code in enumerate(lines, 1) if text and text in code), None)
        kind = self.kind if text else 0
        return ReproProof(
            outcome=[ReproOutcome.PASSED, ReproOutcome.ASSERTION_FAILED, ReproOutcome.SCRIPT_ERROR, ReproOutcome.ENV_ERROR][kind],
            exit_code=kind, failing_line=line, failing_statement=lines[line - 1].strip() if line else None,
            error=self.error if text else None, page_evidence=self.page if text else None,
            repro_script_path=str(attempt_dir / "repro.py"), artifacts_dir=str(attempt_dir / "artifacts"),
        )

    def go(self) -> Stage2Result:
        return run_stage2(
            self.state, self.repo, "http://site/", self.repo.parent / "art",
            model=self.model, logger=EventLogger(self.log), runner_fn=self.browser,
        )

    def asked(self) -> list[str]:
        return [name for name, _ in self.model.capture.get("structured_calls", [])]

    def message(self, name: str, number: int = 0) -> str:
        return [m for n, m in self.model.capture["structured_calls"] if n == name][number][1].content


def test_every_way_in_is_tried_and_code_is_read_only_after_a_failure(repo: Path) -> None:
    run = _Run(repo, ["'join-dialog'", None], plans=[_plan("open-hero", "open-header")], judged=[_judge()], found=[_cause()])
    result = run.go()

    assert run.attempts == ["attempt_1", "attempt_2"]
    assert run.asked() == ["PagePlan", "DiagnosticReport", "CodeCause"]
    assert (result.bug_proven, result.stop_reason, result.guilty_files) == (True, None, ["src/App.js"])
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
    assert result.stop_reason == "not_reproduced" and result.status == RunStatus.ESCALATED
    assert run.asked() == ["PagePlan"], "no model may turn a working page into a bug"


@pytest.mark.parametrize(
    ("error", "stop_reason"),
    [
        ("Timeout. <div class='banner'></div> intercepts pointer events", None),
        ("Timeout. waiting for get_by_test_id", None),
        ("strict mode violation: resolved to 2 elements", "could_not_test"),
    ],
)
def test_a_click_that_cannot_happen_is_a_failed_step(repo: Path, error: str, stop_reason: str | None) -> None:
    run = _Run(repo, [".click()"] * 2, plans=[_plan("open-hero"), _plan("open-hero")], judged=[_judge()], found=[_cause()])
    run.kind, run.error = 2, error
    assert run.go().stop_reason == stop_reason


@pytest.mark.parametrize("tag", [TriageTag.CONFIG_ENV, TriageTag.INFRA_DEPENDENCY])
def test_a_setup_problem_is_not_a_bug(repo: Path, tag: TriageTag) -> None:
    run = _Run(repo, ["'join-email'"], plans=[_plan("open-hero")], judged=[_judge(tag=tag)])
    result = run.go()
    assert (result.stop_reason, result.bug_proven) == ("setup_problem", False)
    assert run.asked() == ["PagePlan", "DiagnosticReport"], "no second plan and no code search"


def test_a_missing_setting_shown_on_the_page_stops_without_asking_a_model(repo: Path) -> None:
    run = _Run(repo, ["'join-email'"] * 2, plans=[_plan("open-hero", "open-header")])
    run.page = PageEvidence(status_and_alerts=[{"text": "Verification is not configured yet.", "visible": True}])
    result = run.go()
    assert result.stop_reason == "setup_problem"
    assert "Verification is not configured yet." in result.tried[0]
    assert run.asked() == ["PagePlan"]


@pytest.mark.parametrize("kind", [1, 2, 3])
def test_a_page_that_never_opened_is_not_a_bug_and_not_a_wrong_plan(repo: Path, kind: int) -> None:
    run = _Run(repo, ["page.goto"] * 2, plans=[_plan("open-hero", "open-header")])
    run.kind, run.error = kind, "Page.goto: Timeout 15000ms exceeded.\nCall log:"
    result = run.go()
    assert (result.stop_reason, result.bug_proven) == ("could_not_test", False)
    assert result.tried[0] == "open-hero: could not be tried (Page.goto: Timeout 15000ms exceeded.)"
    assert "Page.goto: Timeout" in run.log.read_text(encoding="utf-8")
    assert run.asked() == ["PagePlan"] and len(run.attempts) == 2


def test_ways_run_together_and_results_keep_the_order_of_the_plan(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("BF_RUNNER_SOCKET", "runner.sock")
    second_done = threading.Event()

    def _browser(target_url: str, attempt_dir: Path, script: str) -> ReproProof:
        if attempt_dir.name == "attempt_1":
            assert second_done.wait(5), "the second test must not wait for the first"
        else:
            second_done.set()
        return ReproProof(outcome=ReproOutcome.PASSED, exit_code=0, repro_script_path="r.py", artifacts_dir="a")

    run = _Run(repo, [], plans=[_plan("open-hero", "open-header")])
    monkeypatch.setattr(run, "browser", _browser)
    assert [line.split(":")[0] for line in run.go().tried] == ["open-hero", "open-header"]
    assert [way["proof"]["attempt"] for way in run.state["repro_history"]] == [1, 2]


def test_without_the_runner_tests_share_one_website_so_they_run_one_at_a_time(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("BF_RUNNER_SOCKET", raising=False)
    run, busy = _Run(repo, [None] * 3, plans=[_plan("open-hero", "open-header", "open-hero")]), threading.Lock()

    def _browser(target_url: str, attempt_dir: Path, script: str) -> ReproProof:
        assert busy.acquire(blocking=False), "two tests used the only website together"
        try:
            time.sleep(0.02)
            return _Run.browser(run, target_url, attempt_dir, script)
        finally:
            busy.release()

    run.browser = _browser
    assert run.go().stop_reason == "not_reproduced"


@pytest.mark.parametrize(
    ("second_fails", "second_judge", "stop_reason"),
    [(None, [], "not_reproduced"), ("'join-dialog'", ["same_failure"], None), ("'join-dialog'", ["unclear"], "proof_does_not_match_report")],
)
def test_wrong_steps_are_corrected_once(repo: Path, second_fails: str | None, second_judge: list[str], stop_reason: str | None) -> None:
    run = _Run(
        repo, ["'join-email'", second_fails], plans=[_plan("open-hero"), _plan("open-header")],
        judged=[_judge("different_failure", why="THE DRAWER WAS CLOSED"), *map(_judge, second_judge)], found=[_cause()],
    )
    assert run.go().stop_reason == stop_reason
    assert run.attempts == ["attempt_1", "attempt_2"]
    assert "THE DRAWER WAS CLOSED" in run.message("PagePlan", 1) and "- button Join" in run.message("PagePlan", 1)
    assert len(run.state["repro_history"]) == 2


def test_a_correction_gets_the_evidence_of_the_test_that_was_judged(repo: Path) -> None:
    run = _Run(repo, [], plans=[_plan("open-hero", "open-header"), _plan("open-hero")], judged=[_judge("different_failure")])
    errors = iter(["FIRST PAGE NEVER OPENED", "HEADER DID NOTHING", None])
    failed_at = {"FIRST PAGE NEVER OPENED": "page.goto", "HEADER DID NOTHING": "'join-email'", None: None}

    def _browser(target_url: str, attempt_dir: Path, script: str) -> ReproProof:
        run.error = error = next(errors)
        run.fails_at.append(failed_at[error])
        return _Run.browser(run, target_url, attempt_dir, script)

    run.browser = _browser
    assert run.go().stop_reason == "not_reproduced"
    asked = run.message("PagePlan", 1)
    assert "Error:\nHEADER DID NOTHING" in asked and "Error:\nFIRST PAGE NEVER OPENED" not in asked


@pytest.mark.parametrize("second", [[PagePlan(cannot_test="Not in the map.")], [_plan("open-footer")] * 2])
def test_a_correction_without_a_new_plan_keeps_the_first_result(repo: Path, second: list[PagePlan]) -> None:
    run = _Run(repo, ["'join-email'"], plans=[_plan("open-hero"), *second], judged=[_judge("different_failure")])
    result = run.go()
    assert result.stop_reason == "proof_does_not_match_report" and result.diagnosis is not None
    assert "FAILED at 'see join-email'" in result.tried[0]
    assert result.not_tested_because, "the result also says why there was no second try"


def test_a_plan_with_an_invented_name_is_sent_back_and_never_runs(repo: Path) -> None:
    run = _Run(repo, [None], plans=[_plan("open-footer"), _plan("open-hero")])
    assert run.go().stop_reason == "not_reproduced"
    assert "'open-footer' is not an element name in the feature map" in run.message("PagePlan", 1)

    run = _Run(repo, [], plans=[_plan("open-footer"), _plan("open-footer")])
    result = run.go()
    assert result.stop_reason == "nothing_was_run" and "open-footer" in result.not_tested_because
    assert run.attempts == [] and run.state["status"] == RunStatus.ESCALATED


def test_nothing_runs_without_a_feature_map_or_feature(repo: Path) -> None:
    run = _Run(repo, [], plans=[PagePlan(cannot_test="No billing page in the map.")])
    result = run.go()
    assert (result.stop_reason, result.not_tested_because) == ("nothing_was_run", "No billing page in the map.")

    (repo / "feature_map.md").unlink()
    run = _Run(repo, [])
    assert "no feature_map.md" in run.go().not_tested_because
    assert run.asked() == [] and run.state["status"] == RunStatus.ESCALATED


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
    bad = [_cause(file, quote), _cause(file, quote)]
    run = _Run(repo, ["'join-dialog'"], plans=[_plan("open-hero")], judged=[_judge()], found=bad)
    result = run.go()
    assert (result.bug_proven, result.guilty_files, result.stop_reason) == (True, [], "code_not_found")
    assert result.proceed_to_stage3 is False
    assert run.asked().count("CodeCause") == 2, "asked again once, never more"
    sent = run.model.capture["structured_calls"][-1][1][-1].content
    assert file in sent and quote in sent and problem in sent


def test_a_rejected_quote_is_explained_and_can_be_corrected(repo: Path) -> None:
    found = [_cause(quote=");"), _cause()]
    run = _Run(repo, ["'join-dialog'"], plans=[_plan("open-hero")], judged=[_judge()], found=found)
    result = run.go()
    assert (result.stop_reason, result.guilty_files) == (None, ["src/App.js"])
    # The rejected answer stays in the log, so a wrong rejection can be found later.
    assert '"quote": ");"' in run.log.read_text(encoding="utf-8")


@pytest.mark.parametrize("answer", [CodeCause(reason="Not found."), CodeCause(causes=_cause().causes + _cause(quote=");").causes)])
def test_the_ai_is_not_asked_again_without_a_reason(repo: Path, answer: CodeCause) -> None:
    run = _Run(repo, ["'join-dialog'"], plans=[_plan("open-hero")], judged=[_judge()], found=[answer])
    run.go()
    assert run.asked().count("CodeCause") == 1


def test_a_search_that_runs_out_of_steps_still_answers(repo: Path) -> None:
    run = _Run(repo, ["'join-dialog'"], plans=[_plan("open-hero")], judged=[_judge()], found=[_cause()])
    run.model.loop_forever = True
    assert run.go().guilty_files == ["src/App.js"]
    sent = run.model.capture["structured_calls"][-1][1]
    answered = {m.tool_call_id for m in sent if m.type == "tool"}
    assert answered and all(c["id"] in answered for m in sent for c in getattr(m, "tool_calls", None) or [])


def test_a_model_error_ends_the_run_as_failed(repo: Path) -> None:
    run = _Run(repo, [], plans=[RuntimeError("model down")])
    with pytest.raises(RuntimeError, match="model down"):
        run.go()
    assert run.state["status"] == RunStatus.FAILED
    assert json.loads(run.log.read_text(encoding="utf-8").splitlines()[-1])["event"] == "stage_failed"
    run.state["intent"] = None
    with pytest.raises(ValueError, match="intent"):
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


def _wire_cli(
    monkeypatch: pytest.MonkeyPatch,
    model: _FakeStage2Model,
    browser: Any,
) -> None:
    """Route cli.main to fake models and a fake browser without ever invoking Docker."""
    monkeypatch.setattr(docker_runner, "run_in_docker", lambda *a, **k: pytest.fail("Docker was called"))
    for mod in (models, stage1_intent, reproduce, classify, investigate):
        monkeypatch.setattr(mod, "get_model", lambda *a, **k: model)
    real_run_stage2 = stage2_repro.run_stage2
    monkeypatch.setattr(cli, "run_stage2", lambda *a, **k: real_run_stage2(*a, runner_fn=browser, **k))


@pytest.mark.parametrize(
    ("search_reply", "summary_replies", "expected_type"),
    [
        (
            [ModelRateLimitError("429 Too Many Requests env=made-up-env-secret-999 token=sk-abcd1234efgh5678ijkl90")],
            [],
            "ModelRateLimitError",
        ),
        ([], [TimeoutError("upstream timed out env=made-up-env-secret-999")], "TimeoutError"),
        (
            [],
            [
                OutputParserException("bad json 1"),
                OutputParserException("bad json 2 token=sk-abcd1234efgh5678ijkl90"),
            ],
            "OutputParserException",
        ),
        ([], [None, None], "OutputParserException"),
    ],
    ids=["search_rate_limit", "summary_timeout", "summary_unparseable", "summary_empty"],
)
def test_cli_keeps_proven_bug_when_code_search_fails(
    repo: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    search_reply: list[Any],
    summary_replies: list[Any],
    expected_type: str,
) -> None:
    monkeypatch.setenv("MADE_UP_API_KEY", "made-up-env-secret-999")
    run = _Run(repo, ["'join-dialog'"])
    intent = BugIntent(page="/", expected_behavior="Form opens", actual_behavior="Nothing", possible_failure="?")
    model = _FakeStage2Model(
        tool_replies=list(search_reply),
        structured_outputs={
            BugIntent: [intent],
            PagePlan: [_plan("open-hero")],
            DiagnosticReport: [_judge()],
            CodeCause: list(summary_replies),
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

    stdout = capsys.readouterr().out
    assert exit_code == 1
    assert "made-up-env-secret-999" not in stdout
    assert "sk-abcd1234efgh5678ijkl90" not in stdout
    payload = json.loads(stdout)
    stage2 = payload["stage2"]
    assert stage2["bug_proven"] is True
    assert stage2["diagnosis"]["proof_match"] == "same_failure"
    assert stage2["diagnosis"]["evidence_summary"] == "Nothing opened"
    assert "FAILED at 'see join-dialog'" in stage2["tried"][0]
    assert stage2["repro_script_path"] and "attempt_1" in stage2["repro_script_path"]
    assert stage2["stop_reason"] == "code_search_failed"
    assert stage2["proceed_to_stage3"] is False
    assert stage2["status"] == "failed"
    assert stage2["stage_error"]["stage"] == "investigate"
    assert stage2["stage_error"]["error_type"] == expected_type
    assert stage2["stage_error"]["error"]
    if "made-up-env-secret-999" in str(search_reply or summary_replies):
        assert "[hidden]" in stage2["stage_error"]["error"]

    log_raw = log_path.read_text(encoding="utf-8")
    assert "made-up-env-secret-999" not in log_raw
    assert "sk-abcd1234efgh5678ijkl90" not in log_raw
    events = [(json.loads(line)["stage"], json.loads(line)["event"]) for line in log_raw.splitlines()]
    assert ("investigate", "stage_failed") in events
    assert ("run", "usage") in events


@pytest.mark.parametrize(
    ("second_plans", "second_judged", "expected_stage", "expected_reason"),
    [
        (
            [ModelRateLimitError("429 on second plan key=made-up-plan-secret-123")],
            [],
            "reproduce",
            "reproduce_failed",
        ),
        (
            [OutputParserException("bad plan 1"), OutputParserException("bad plan 2")],
            [],
            "reproduce",
            "reproduce_failed",
        ),
        (
            [_plan("open-header")],
            [TimeoutError("classify timed out key=made-up-plan-secret-123")],
            "classify",
            "classify_failed",
        ),
    ],
    ids=["second_plan_rate_limit", "second_plan_unparseable", "second_classify_timeout"],
)
def test_cli_keeps_first_diagnosis_when_second_attempt_fails(
    repo: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    second_plans: list[Any],
    second_judged: list[Any],
    expected_stage: str,
    expected_reason: str,
) -> None:
    monkeypatch.setenv("MADE_UP_PLAN_KEY", "made-up-plan-secret-123")
    run = _Run(repo, ["'join-email'", "'join-dialog'"])
    intent = BugIntent(page="/", expected_behavior="Form opens", actual_behavior="Nothing", possible_failure="?")
    model = _FakeStage2Model(
        structured_outputs={
            BugIntent: [intent],
            PagePlan: [_plan("open-hero"), *second_plans],
            DiagnosticReport: [_judge("different_failure", why="THE DRAWER WAS CLOSED"), *second_judged],
            CodeCause: [],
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

    stdout = capsys.readouterr().out
    assert exit_code == 1
    assert "made-up-plan-secret-123" not in stdout
    payload = json.loads(stdout)
    stage2 = payload["stage2"]
    assert stage2["bug_proven"] is False
    assert stage2["diagnosis"]["proof_match"] == "different_failure"
    assert stage2["diagnosis"]["evidence_summary"] == "THE DRAWER WAS CLOSED"
    assert "FAILED at 'see join-email'" in stage2["tried"][0]
    assert stage2["repro_script_path"] and "attempt_1" in stage2["repro_script_path"]
    assert stage2["stop_reason"] == expected_reason
    assert stage2["proceed_to_stage3"] is False
    assert stage2["status"] == "failed"
    assert stage2["stage_error"]["stage"] == expected_stage
    assert stage2["stage_error"]["error"]


def test_first_classify_failure_preserves_browser_evidence(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("MADE_UP_CLASSIFY_KEY", "made-up-classify-secret-777")
    run = _Run(
        repo,
        ["'join-dialog'"],
        plans=[_plan("open-hero")],
        judged=[ModelRateLimitError("429 during classify made-up-classify-secret-777")],
    )
    result = run.go()
    assert result.diagnosis is None
    assert result.bug_proven is False
    assert result.stop_reason == "classify_failed"
    assert result.proceed_to_stage3 is False
    assert result.status == RunStatus.FAILED
    assert run.state["status"] == RunStatus.FAILED
    assert "FAILED at 'see join-dialog'" in result.tried[0]
    assert result.repro_script_path and "attempt_1" in result.repro_script_path
    assert result.stage_error is not None
    assert result.stage_error.stage.value == "classify"
    assert "made-up-classify-secret-777" not in result.stage_error.error
    assert "[hidden]" in result.stage_error.error


@pytest.mark.parametrize(
    "exc_factory",
    [
        lambda: TypeError("programming bug"),
        lambda: KeyError("missing_key"),
        lambda: AttributeError("no attr"),
        lambda: ValueError("contract error"),
        lambda: RuntimeError("unexpected runtime bug"),
        lambda: KeyboardInterrupt(),
    ],
    ids=["TypeError", "KeyError", "AttributeError", "ValueError", "RuntimeError", "KeyboardInterrupt"],
)
def test_programming_errors_and_keyboard_interrupt_are_never_swallowed(
    repo: Path, exc_factory: Any
) -> None:
    exc_type = type(exc_factory())

    # During code search after a proven bug: must still propagate.
    run_inv = _Run(
        repo, ["'join-dialog'"], plans=[_plan("open-hero")], judged=[_judge()], found=[exc_factory()]
    )
    with pytest.raises(exc_type):
        run_inv.go()

    # During second plan after first diagnosis: must still propagate.
    run_second = _Run(
        repo,
        ["'join-email'"],
        plans=[_plan("open-hero"), exc_factory()],
        judged=[_judge("different_failure")],
    )
    with pytest.raises(exc_type):
        run_second.go()


def _make_validation_error() -> ValidationError:
    try:
        PagePlan.model_validate({"phone_screen": "not-a-bool-dict", "ways_in": "not-a-list"})
    except ValidationError as exc:
        return exc
    raise AssertionError("expected ValidationError")


@pytest.mark.parametrize(
    "first_bad",
    [None, OutputParserException("malformed json"), _make_validation_error()],
    ids=["empty_none", "output_parser_exception", "validation_error"],
)
def test_empty_or_malformed_structured_output_retries_once(repo: Path, first_bad: Any) -> None:
    # Stage 2: retry succeeds in make_plan, run_classify, and run_investigate.
    run = _Run(
        repo,
        ["'join-dialog'"],
        plans=[first_bad, _plan("open-hero")],
        judged=[first_bad, _judge()],
        found=[first_bad, _cause()],
    )
    result = run.go()
    assert (result.bug_proven, result.stop_reason, result.guilty_files) == (True, None, ["src/App.js"])
    assert run.asked() == [
        "PagePlan", "PagePlan",
        "DiagnosticReport", "DiagnosticReport",
        "CodeCause", "CodeCause",
    ]

    # Stage 1 also retries once on empty or malformed structured output.
    intent = BugIntent(page="/", expected_behavior="Opens", actual_behavior="Nothing", possible_failure="?")
    stage1_model = _FakeStage2Model(structured_outputs={BugIntent: [first_bad, intent]})
    state = create_initial_state(BugReportInput(text="Joining fails"), run_id="run-s1-retry")
    s1 = run_stage1(state, model=stage1_model)
    assert s1.intent == intent
    assert [n for n, _ in stage1_model.capture["structured_calls"]] == ["BugIntent", "BugIntent"]


def test_provider_sdk_errors_preserve_proven_bug(repo: Path) -> None:
    import httpx

    run = _Run(
        repo,
        ["'join-dialog'"],
        plans=[_plan("open-hero")],
        judged=[_judge()],
        found=[httpx.ReadTimeout("read timed out")],
    )
    result = run.go()
    assert result.bug_proven is True
    assert result.stop_reason == "code_search_failed"
    assert result.status == RunStatus.FAILED
    assert result.stage_error is not None
    assert result.stage_error.error_type == "ReadTimeout"
