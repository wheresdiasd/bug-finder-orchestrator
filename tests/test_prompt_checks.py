"""Mocked unit tests verifying the prompt_checks harness (datasets, deterministic checks, and CLI runner — no live LLM calls)."""

from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from langsmith.evaluation import EvaluationResult
from pydantic import ValidationError

from prompt_checks.checks import check_case, make_langsmith_checkers
from prompt_checks.datasets import (
    DATASETS_DIR,
    SUPPORTED_PROMPTS,
    CheckCase,
    PromptId,
    known_prompt,
    load_dataset,
    sync_langsmith_dataset,
)
from prompt_checks.run_checks import build_parser
from prompt_checks.run_checks import main as checks_main
from prompt_checks.targets import run_check_target
from src.orchestrator.prompt_registry import load_manifest
from src.orchestrator.schemas import ReportSummary
from src.orchestrator.stage2_schemas import (
    SuspectedCode,
    CodeQuote,
    FailureOpinion,
    CheckPlan,
    ProblemMatch,
    Step,
    StepAction,
    TriageTag,
    WayIn,
)
from src.sandbox.check_spec import parse_check_spec
from src.sandbox.results import BrowserRecord

REPO_ROOT = Path(__file__).resolve().parent.parent


def test_all_check_datasets_load_with_unique_ids_and_valid_schemas() -> None:
    """All 4 JSONL datasets load cleanly, have unique IDs, and validate against stage schemas."""
    expected_counts = {
        "extract_bug_intent": 13,
        "plan_page_steps": 5,
        "classify_bug_diagnosis": 35,
        "investigate_codebase": 3,
    }
    for prompt_id in SUPPORTED_PROMPTS:
        cases = load_dataset(prompt_id)
        assert len(cases) == expected_counts[prompt_id]
        ids = [c.id for c in cases]
        assert len(ids) == len(set(ids)), f"Duplicate IDs in {prompt_id}"

        limited = load_dataset(prompt_id, limit=2)
        assert len(limited) == 2

        for case in cases:
            if prompt_id != "extract_bug_intent":
                ReportSummary.model_validate(case.inputs["summary"])
            if prompt_id == "classify_bug_diagnosis":
                BrowserRecord.model_validate(case.inputs["record"])
            if prompt_id in ("plan_page_steps", "investigate_codebase"):
                assert (REPO_ROOT / case.inputs["repo_path"]).is_dir()


def test_good_and_bad_pairs_differ_only_in_the_check() -> None:
    """Each bad case is its good twin with one wrong check, so a different answer can only come from that."""
    cases = {c.id: c.inputs for c in load_dataset("classify_bug_diagnosis") if "pair" in c.tags}
    good_ids = [i for i in cases if i.endswith("_good")]
    assert len(good_ids) == 10 and len(cases) == 20
    for good_id in good_ids:
        good, bad = cases[good_id], cases[good_id.removesuffix("good") + "bad"]
        assert good["summary"] == bad["summary"]
        good_spec = parse_check_spec(json.loads(good["script"]))
        bad_spec = parse_check_spec(json.loads(bad["script"]))
        assert (good_spec.route, good_spec.phone_screen, good_spec.steps[:-1]) == (
            bad_spec.route, bad_spec.phone_screen, bad_spec.steps[:-1]
        )
        assert good_spec.steps[-1] != bad_spec.steps[-1]
        differs = {k for k in good["record"] if good["record"][k] != bad["record"][k]}
        assert differs == {"error", "failing_statement"}
        for inputs in (good, bad):
            spec = parse_check_spec(json.loads(inputs["script"]))
            assert spec.steps[inputs["record"]["failing_step"]].describe() == inputs["record"]["failing_statement"]


def test_deterministic_checks_pass_and_fail_expected_cases() -> None:
    """Deterministic checks catch contract regressions and pass valid outputs."""
    # 1. extract_bug_intent
    g_ok = check_case(
        "extract_bug_intent",
        {
            "status": "complete",
            "proceed_to_stage2": True,
            "summary": {
                "is_bug_report": True,
                "page": "/checkout",
                "expected_behavior": "Discount applies",
                "actual_behavior": "Stays $100",
                "possible_failure": "Promo handler fails",
                "missing_info": [],
            },
        },
        {
            "is_bug_report": True,
            "expected_status": "complete",
            "expect_missing_info": False,
            "expected_page_keywords": ["checkout"],
        },
    )
    assert g_ok.passed is True

    g_bad = check_case(
        "extract_bug_intent",
        {
            "status": "complete",
            "proceed_to_stage2": True,
            "summary": {"is_bug_report": True, "page": "/", "expected_behavior": "", "actual_behavior": "", "possible_failure": "", "missing_info": []},
        },
        {"is_bug_report": False, "expected_status": "not_a_bug"},
    )
    assert g_bad.passed is False
    assert g_bad.scores["is_bug_report_exact"] == 0.0
    assert g_bad.scores["status_exact"] == 0.0

    # 2. plan_page_steps
    plan = {
        "ways_in": [{"label": "page", "route": "/", "steps": []}],
        "then": [{"action": "click", "name": "#apply", "value": ""}, {"action": "text", "name": "#total", "value": "$80"}],
        "cannot_test": "",
    }
    wanted = {"expect_plan": True, "must_use": ["#apply"], "must_check": ["#total"]}
    assert check_case("plan_page_steps", {"plan": plan, "problem": None}, wanted).passed is True
    assert check_case("plan_page_steps", {"plan": plan, "problem": "bad name"}, wanted).passed is False
    assert check_case("plan_page_steps", {"plan": plan, "problem": None}, wanted | {"must_check": ["#apply"]}).passed is False
    refused = {"ways_in": [], "then": [], "cannot_test": "No billing page in the map."}
    assert check_case("plan_page_steps", {"plan": refused, "problem": None}, {"expect_plan": False}).passed is True
    assert check_case("plan_page_steps", {"plan": plan, "problem": None}, {"expect_plan": False}).passed is False

    # 3. classify_bug_diagnosis
    judged = {"problem_seen": True, "opinion": {"problem_match": "same_problem", "triage_tag": "ui_functional", "confidence": 0.9, "evidence_summary": ""}}
    wanted = {"problem_seen": True, "allowed_tags": ["ui_functional"], "matches_report": True, "min_confidence": 0.6}
    assert check_case("classify_bug_diagnosis", judged, wanted).passed is True
    wrong = check_case("classify_bug_diagnosis", judged, {"problem_seen": False, "allowed_tags": ["config_env"], "matches_report": False})
    assert wrong.scores == {"problem_seen_exact": 0.0, "triage_tag_allowed": 0.0, "problem_match_exact": 0.0}

    # 4. investigate_codebase: the first file counts, because that is where a fix starts
    causes = {"causes": [{"file": "server.py", "quote": "", "why": ""}, {"file": "app.js", "quote": "", "why": ""}]}
    assert check_case("investigate_codebase", causes, {"first_file": "server.py"}).passed is True
    assert check_case("investigate_codebase", causes, {"first_file": "app.js"}).passed is False
    assert check_case("investigate_codebase", {"causes": []}, {"first_file": "server.py"}).passed is False

    # LangSmith checker wrapper handles normal + error runs
    checker = make_langsmith_checkers("extract_bug_intent")[0]
    err_res = checker(SimpleNamespace(error="Boom", outputs=None), SimpleNamespace(outputs={}))
    assert err_res["results"][0]["score"] == 0.0
    assert "Boom" in err_res["results"][0]["comment"]


def test_local_checks_cli_single_all_and_compare_modes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """CLI runs --local single, --prompt all, --output JSON, and --compare v1 v2 diff/deltas."""
    prompts_dir = tmp_path / "prompts"
    prompts_dir.mkdir()
    (prompts_dir / "manifest.json").write_text(
        json.dumps(
            {
                "extract_bug_intent": "v1",
                "plan_page_steps": "v1",
                "classify_bug_diagnosis": "v1",
                "investigate_codebase": "v1",
            }
        ),
        encoding="utf-8",
    )
    for pid, stage, schema in [
        ("extract_bug_intent", "extract_intent", "ReportSummary"),
        ("plan_page_steps", "reproduce", "CheckPlan"),
        ("classify_bug_diagnosis", "classify", "FailureOpinion"),
        ("investigate_codebase", "investigate", "SuspectedCode"),
    ]:
        pdir = prompts_dir / pid
        pdir.mkdir()
        for ver, line in [("v1", "Baseline prompt."), ("v2", "Sharper v2 prompt.")]:
            (pdir / f"{ver}.md").write_text(
                f"---\nid: {pid}\nstage: {stage}\nversion: {ver}\ndomain: d\n"
                f"output_schema: {schema}\nresponsibility: r\n---\n\n# Role & Domain\n{line}\n",
                encoding="utf-8",
            )

    def _fake_target(
        prompt_id: str,
        inputs: dict[str, Any],
        *,
        prompt_version: str | None = None,
        model: Any = None,
    ) -> dict[str, Any]:
        if prompt_id == "extract_bug_intent":
            text = inputs["text"]
            is_complete = "SAVE20" in text
            # Deliberately flip behavior between v1 and v2 on case 2 to test regression/improvement tracking
            if prompt_version == "v1":
                return {
                    "status": "complete" if is_complete else "not_a_bug",
                    "proceed_to_stage2": True,
                    "summary": {
                        "is_bug_report": is_complete,
                        "page": "/checkout" if is_complete else "/",
                        "expected_behavior": "", "actual_behavior": "", "possible_failure": "",
                        "missing_info": [],
                    },
                }
            return {
                "status": "complete",
                "proceed_to_stage2": True,
                "summary": {
                    "is_bug_report": True,
                    "page": "/login" if "login" in text.lower() else "/checkout",
                    "expected_behavior": "", "actual_behavior": "", "possible_failure": "",
                    "missing_info": [],
                },
            }
        if prompt_id == "classify_bug_diagnosis":
            return {"problem_seen": True, "opinion": {"problem_match": "same_problem", "triage_tag": "ui_functional", "confidence": 0.9, "evidence_summary": ""}}
        if prompt_id == "plan_page_steps":
            steps = [{"action": "click", "name": n} for n in ("#promo-code", "#apply-promo")] + [{"action": "text", "name": "#total"}]
            return {"plan": {"ways_in": [{"label": "page", "steps": []}], "then": steps}, "problem": None}
        return {"causes": [{"file": "server.py", "quote": "", "why": ""}]}

    monkeypatch.setattr("prompt_checks.run_checks.run_check_target", _fake_target)
    monkeypatch.setattr("prompt_checks.run_checks.get_model_by_spec", lambda spec: f"mock:{spec}")

    # 1. --compare v1 v2
    out_cmp = tmp_path / "compare.json"
    rc = checks_main(
        [
            "--prompt", "extract_bug_intent",
            "--compare", "v1", "v2",
            "--local",
            "--limit", "2",
            "--model", "openrouter:z-ai/glm-5.3:free",
            "--prompts-dir", str(prompts_dir),
            "--output", str(out_cmp),
        ]
    )
    assert rc == 0
    cmp_stdout = capsys.readouterr().out
    assert "-Baseline prompt." in cmp_stdout
    assert "+Sharper v2 prompt." in cmp_stdout
    assert "FAIL -> PASS | intent_complete_login_500" in cmp_stdout
    saved_cmp = json.loads(out_cmp.read_text(encoding="utf-8"))
    assert saved_cmp["left"]["pass_rate"] == 0.5
    assert saved_cmp["right"]["pass_rate"] == 1.0

    # 2. --prompt all --local --limit 1
    out_all = tmp_path / "all.json"
    rc_all = checks_main(
        [
            "--prompt", "all",
            "--local",
            "--limit", "1",
            "--prompts-dir", str(prompts_dir),
            "--output", str(out_all),
        ]
    )
    assert rc_all == 0
    all_stdout = capsys.readouterr().out
    assert "extract_bug_intent@v1" in all_stdout
    assert "investigate_codebase@v1" in all_stdout
    all_payload = json.loads(out_all.read_text(encoding="utf-8"))
    assert len(all_payload) == 4

    # 3. Guardrail errors
    with pytest.raises(ValueError, match="--compare cannot be combined with --version"):
        checks_main(["--prompt", "extract_bug_intent", "--compare", "v1", "v2", "--version", "v1", "--local"])
    with pytest.raises(ValueError, match="--compare cannot be combined with --prompt all"):
        checks_main(["--prompt", "all", "--compare", "v1", "v2", "--local"])


def test_langsmith_sync_idempotency_and_checks_metadata(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """sync_langsmith_dataset avoids duplicates and run_langsmith_checks passes prompt metadata."""
    cases = [
        CheckCase(id="c1", inputs={"text": "a"}, expected={"is_bug_report": True}, tags=["t1"]),
        CheckCase(id="c2", inputs={"text": "b"}, expected={"is_bug_report": False}, tags=["t2"]),
    ]

    class _FakeLSClient:
        def __init__(self) -> None:
            self.datasets: set[str] = set()
            self.examples: list[Any] = [
                SimpleNamespace(
                    id="ex-1",
                    inputs={"text": "a"},
                    outputs={"is_bug_report": True},
                    metadata={"case_id": "c1", "tags": ["t1"]},
                ),
            ]
            self.created: list[str] = []
            self.updated: list[str] = []

        def has_dataset(self, *, dataset_name: str) -> bool:
            return dataset_name in self.datasets

        def create_dataset(self, *, dataset_name: str, description: str) -> None:
            self.datasets.add(dataset_name)

        def list_examples(self, *, dataset_name: str) -> list[Any]:
            return list(self.examples)

        def create_example(self, *, inputs: Any, outputs: Any, metadata: Any, dataset_name: str) -> None:
            self.created.append(metadata["case_id"])
            self.examples.append(
                SimpleNamespace(id=f"ex-{len(self.examples)+1}", inputs=inputs, outputs=outputs, metadata=metadata)
            )

        def update_example(self, ex_id: str, *, inputs: Any, outputs: Any, metadata: Any) -> None:
            self.updated.append(ex_id)

    client = _FakeLSClient()
    ds_name = sync_langsmith_dataset("extract_bug_intent", cases, client)
    assert ds_name == "bug-finder-checks-extract_bug_intent"
    assert client.created == ["c2"]
    assert client.updated == []

    # Modify c1 inputs and re-sync: updates c1, does not duplicate c2
    cases_changed = [
        CheckCase(id="c1", inputs={"text": "a-updated"}, expected={"is_bug_report": True}, tags=["t1"]),
        cases[1],
    ]
    sync_langsmith_dataset("extract_bug_intent", cases_changed, client)
    assert client.created == ["c2"]
    assert client.updated == ["ex-1"]

    # Now test CLI LangSmith path with mocked Client and evaluate()
    captured: dict[str, Any] = {}

    class _FakeEvalResults(list):
        experiment_name = "extract_bug_intent-v1-exp"
        url = "https://smith.langchain.com/o/test/datasets/1/compare"

    def _fake_evaluate(target: Any, **kwargs: Any) -> _FakeEvalResults:
        captured["kwargs"] = kwargs
        t0 = datetime(2026, 12, 18, 12, 0, 0, tzinfo=timezone.utc)
        t1 = datetime(2026, 12, 18, 12, 0, 1, tzinfo=timezone.utc)
        return _FakeEvalResults(
            [
                {
                    "example": SimpleNamespace(metadata={"case_id": "intent_complete_checkout_save20"}),
                    "run": SimpleNamespace(error=None, start_time=t0, end_time=t1),
                    "evaluation_results": {
                        "results": [
                            EvaluationResult(key="pass", score=1.0, comment=""),
                            EvaluationResult(key="status_exact", score=1.0),
                        ]
                    },
                }
            ]
        )

    monkeypatch.setenv("LANGSMITH_API_KEY", "lsv2_real_looking_test_key")
    monkeypatch.setattr("langsmith.Client", lambda: client)
    monkeypatch.setattr("langsmith.evaluation.evaluate", _fake_evaluate)
    monkeypatch.setattr("prompt_checks.run_checks.get_model_by_spec", lambda spec: f"mock:{spec}")

    rc = checks_main(
        [
            "--prompt", "extract_bug_intent",
            "--limit", "1",
            "--model", "google_genai:gemini-2.5-flash",
        ]
    )
    assert rc == 0
    stdout = capsys.readouterr().out
    assert "Mode:       langsmith" in stdout
    assert "extract_bug_intent-v1-exp" in stdout
    active_version = load_manifest()["extract_bug_intent"]
    assert captured["kwargs"]["experiment_prefix"].startswith(f"checks-extract_bug_intent-{active_version}-")
    assert captured["kwargs"]["metadata"]["prompt_id"] == "extract_bug_intent"
    assert captured["kwargs"]["metadata"]["prompt_version"] == active_version
    assert captured["kwargs"]["metadata"]["model"] == "google_genai:gemini-2.5-flash"


def test_commands_do_not_load_keys_when_called_from_tests(monkeypatch: pytest.MonkeyPatch) -> None:
    """Only `python -m ...` may load keys. Tests calling main() must never see real ones."""
    from prompt_checks import run_checks
    from src.orchestrator import cli

    for module in (run_checks, cli):
        monkeypatch.setattr(module, "load_keys", lambda: pytest.fail("loaded keys"))
        with pytest.raises(SystemExit):
            module.main(["--help"])


def test_the_judge_gets_the_feature_map_of_a_saved_case() -> None:
    asked: list[str] = []

    class _Judge:
        def with_structured_output(self, schema: Any, **_: Any) -> Any:
            def _invoke(messages: list[Any]) -> Any:
                asked.append(messages[1].content)
                return schema(problem_match="different_problem", triage_tag="other", confidence=1.0, evidence_summary="x")

            return SimpleNamespace(invoke=_invoke)

    cases = [case for case in load_dataset("classify_bug_diagnosis") if case.id.startswith("map_menu")]
    for case in cases:
        run_check_target("classify_bug_diagnosis", case.inputs, model=_Judge())
    assert len(asked) == 2 and all("only on screens narrower than 768 pixels" in text for text in asked)


def test_every_file_in_the_demo_map_exists() -> None:
    demo = REPO_ROOT / "demo_app"
    named = re.findall(r"`([\w/]+\.(?:html|js|py))`", (demo / "feature_map.md").read_text(encoding="utf-8"))
    assert len(named) == 3 and all((demo / name).is_file() for name in named)


def _answering(answers: dict[str, Any]) -> Any:
    """A model that gives the saved answer for whichever schema a stage asks for."""
    return SimpleNamespace(
        with_structured_output=lambda schema, **_: SimpleNamespace(invoke=lambda _messages: answers[schema.__name__])
    )


def test_every_check_can_read_what_its_stage_really_answers(monkeypatch: pytest.MonkeyPatch) -> None:
    """A check reads a stage's JSON by name. If a stage renames a field, this fails here and not as a wrong score."""
    monkeypatch.setattr(
        "src.orchestrator.investigate.create_repo_agent",
        lambda *_a, **_k: SimpleNamespace(stream=lambda sent, **_: iter([{"messages": sent["messages"]}])),
    )
    step = {"action": "text", "name": "#total", "value": "$80.00"}
    model = _answering({
        "ReportSummary": ReportSummary(page="/checkout", expected_behavior="e", actual_behavior="a", possible_failure="p"),
        "CheckPlan": CheckPlan(ways_in=[WayIn(label="page", steps=[Step(action=StepAction.CLICK, name="#apply-promo")])], then=[Step.model_validate(step)]),
        "FailureOpinion": FailureOpinion(problem_match=ProblemMatch.SAME_PROBLEM, triage_tag=TriageTag.UI_FUNCTIONAL, confidence=0.9, evidence_summary="s"),
        "SuspectedCode": SuspectedCode(causes=[CodeQuote(file="server.py", quote="    normalized = code.strip().upper()", why="w")]),
    })
    scored: dict[str, set[str]] = {}
    for prompt_id in SUPPORTED_PROMPTS:
        for case in load_dataset(prompt_id):
            output = run_check_target(prompt_id, case.inputs, model=model)
            scored.setdefault(prompt_id, set()).update(check_case(prompt_id, output, case.expected).scores)
    assert scored == {
        "extract_bug_intent": {
            "is_bug_report_exact", "status_exact", "missing_info_match", "possible_failure_present",
            "failing_step_not_guessed", "page_keyword_hit",
        },
        "plan_page_steps": {"can_run", "uses_the_feature", "checks_the_result", "says_it_cannot_test"},
        "classify_bug_diagnosis": {"problem_seen_exact", "triage_tag_allowed", "problem_match_exact", "confidence_calibrated"},
        "investigate_codebase": {"first_file_exact"},
    }

    # A step that passed is never judged. The check scores that as "no opinion" and does not fail on it.
    passed_case = load_dataset("classify_bug_diagnosis", limit=1)[0]
    inputs = passed_case.inputs | {"record": passed_case.inputs["record"] | {"outcome": "passed"}}
    output = run_check_target("classify_bug_diagnosis", inputs, model=model)
    assert output["opinion"] is None
    unjudged = check_case("classify_bug_diagnosis", output, {"problem_seen": False, "allowed_tags": ["other"], "matches_report": False, "min_confidence": 0.1})
    assert unjudged.scores == {"problem_seen_exact": 1.0, "triage_tag_allowed": 0.0, "problem_match_exact": 1.0, "confidence_calibrated": 0.0}


def test_an_answer_without_a_name_the_check_reads_is_an_error_not_a_score() -> None:
    summary = {"is_bug_report": True, "page": "/", "expected_behavior": "", "actual_behavior": "", "possible_failure": ""}
    wanted = {"is_bug_report": True, "expected_status": "complete"}
    assert check_case("extract_bug_intent", {"status": "complete", "summary": summary}, wanted).passed is True
    wrong_answers: list[tuple[PromptId, dict[str, Any], dict[str, Any]]] = [
        ("extract_bug_intent", {"state": "complete", "summary": summary}, wanted),
        ("extract_bug_intent", {"status": "complete", "summary": summary | {"missing_info": None}}, wanted),
        ("plan_page_steps", {"plan": {"ways_in": [], "then": [], "cannot_test": "no"}}, {"expect_plan": False}),
        ("classify_bug_diagnosis", {"problem_seen": False}, {"problem_seen": False}),
        ("classify_bug_diagnosis", {"proven": False, "opinion": None}, {"problem_seen": False}),
        ("investigate_codebase", {"causes": [{"path": "server.py"}]}, {"first_file": "server.py"}),
        # An answer of another prompt
        ("investigate_codebase", {"status": "complete", "summary": summary}, {"first_file": "server.py"}),
    ]
    for prompt_id, output, expected in wrong_answers:
        with pytest.raises(ValidationError):
            check_case(prompt_id, output, expected)
    # An optional expectation given as null, which is not the same as one left out
    with pytest.raises(ValidationError, match="leave the name out"):
        check_case("extract_bug_intent", {"status": "complete", "summary": summary}, wanted | {"failing_step_known": None})
    # Expectations of another prompt, or none at all
    with pytest.raises(ValidationError):
        check_case("extract_bug_intent", {"status": "complete", "summary": summary}, {"problem_seen": True})
    with pytest.raises(ValidationError):
        check_case("extract_bug_intent", {"status": "complete", "summary": summary}, {})
    with pytest.raises(ValidationError):
        run_check_target("classify_bug_diagnosis", {"text": "the inputs of extract_bug_intent"})


def _one_line(case: CheckCase, **changed: Any) -> str:
    return json.dumps(case.model_dump() | changed)


@pytest.mark.parametrize(
    "prompt_id, part, change, named",
    [
        # A misspelt name used to mean "this check is not wanted", so the case passed without it.
        ("extract_bug_intent", "expected", {"expect_mising_info": True}, "expect_mising_info"),
        ("classify_bug_diagnosis", "expected", {"allowed_tag": ["ui_functional"]}, "allowed_tag"),
        ("classify_bug_diagnosis", "expected", {"allowed_tags": ["ui_functionl"]}, "allowed_tags"),
        ("extract_bug_intent", "expected", {"expected_status": "completed"}, "expected_status"),
        ("extract_bug_intent", "expected", {"is_bug_report": "false"}, "is_bug_report"),
        ("extract_bug_intent", "expected", {"expect_missing_info": None}, "expect_missing_info"),
        ("classify_bug_diagnosis", "expected", {"min_confidence": None}, "min_confidence"),
        ("plan_page_steps", "expected", {"expect_plan": True, "must_use": None}, "must_use"),
        ("plan_page_steps", "expected", {"expect_plan": False, "must_use": ["#total"]}, "must_use"),
        ("plan_page_steps", "expected", {"must_chek": ["#total"]}, "must_chek"),
        ("investigate_codebase", "expected", {"first_file": None}, "first_file"),
        ("classify_bug_diagnosis", "inputs", {"featuremap": "A map"}, "featuremap"),
        ("investigate_codebase", "inputs", {"steps": "click #apply-promo"}, "steps"),
        ("extract_bug_intent", "inputs", {"report": "The inputs of another prompt"}, "report"),
    ],
)
def test_a_wrong_saved_case_stops_the_dataset_from_loading(
    tmp_path: Path, prompt_id: PromptId, part: str, change: dict[str, Any], named: str
) -> None:
    good = load_dataset(prompt_id)[0]
    path = tmp_path / f"{prompt_id}.jsonl"
    path.write_text(_one_line(good) + "\n", encoding="utf-8")
    assert load_dataset(prompt_id, datasets_dir=tmp_path) == [good]

    path.write_text(_one_line(good) + "\n" + _one_line(good, **{part: getattr(good, part) | change}) + "\n", encoding="utf-8")
    with pytest.raises(ValueError, match=f"{prompt_id}.jsonl: case '{good.id}' does not fit(?s:.*){named}"):
        load_dataset(prompt_id, datasets_dir=tmp_path, limit=1)


def test_a_misspelt_name_inside_a_saved_record_or_case_stops_the_dataset_from_loading(tmp_path: Path) -> None:
    good = load_dataset("classify_bug_diagnosis")[0]
    path = tmp_path / "classify_bug_diagnosis.jsonl"
    record = good.inputs["record"]
    assert isinstance(record, dict)
    path.write_text(_one_line(good, inputs=good.inputs | {"record": record | {"page_evidnce": {}}}), encoding="utf-8")
    with pytest.raises(ValueError, match="page_evidnce"):
        load_dataset("classify_bug_diagnosis", datasets_dir=tmp_path)
    path.write_text(json.dumps(good.model_dump() | {"tag": ["pair"]}), encoding="utf-8")
    with pytest.raises(ValidationError, match="tag"):
        load_dataset("classify_bug_diagnosis", datasets_dir=tmp_path)


def test_a_wrong_case_in_the_last_file_stops_the_run_before_any_model_call(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in SUPPORTED_PROMPTS:
        (tmp_path / f"{name}.jsonl").write_text((DATASETS_DIR / f"{name}.jsonl").read_text(encoding="utf-8"), encoding="utf-8")
    last = SUPPORTED_PROMPTS[-1]
    good = load_dataset(last)[0]
    with (tmp_path / f"{last}.jsonl").open("a", encoding="utf-8") as file:
        file.write(_one_line(good, expected=good.expected | {"frist_file": "server.py"}) + "\n")

    model_runs: list[str] = []

    def _count(prompt_id: str, *_args: Any, **_kwargs: Any) -> dict[str, Any]:
        model_runs.append(prompt_id)
        return {}

    monkeypatch.setattr("prompt_checks.run_checks.run_check_target", _count)
    with pytest.raises(ValueError, match=f"{last}.jsonl: case '{good.id}' does not fit(?s:.*)frist_file"):
        checks_main(["--prompt", "all", "--local", "--datasets-dir", str(tmp_path)])
    assert model_runs == []


def test_every_place_that_lists_the_prompts_lists_the_same_four() -> None:
    assert set(SUPPORTED_PROMPTS) == set(load_manifest()) == {path.stem for path in DATASETS_DIR.glob("*.jsonl")}
    choices = next(action.choices for action in build_parser()._actions if action.dest == "prompt")
    assert list(choices or []) == [*SUPPORTED_PROMPTS, "all"]
    for name in SUPPORTED_PROMPTS:
        assert known_prompt(name) == name
    for call in (known_prompt, load_dataset, make_langsmith_checkers):
        with pytest.raises(ValueError, match="Unsupported prompt_id 'plan_page_step'; expected one of: extract_bug_intent, "):
            call("plan_page_step")
