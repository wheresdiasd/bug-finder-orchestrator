"""Mocked unit tests verifying the prompt_checks harness (datasets, deterministic checks, and CLI runner — no live LLM calls)."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from prompt_checks.checks import check_case, make_langsmith_checkers
from prompt_checks.datasets import SUPPORTED_PROMPTS, CheckCase, load_dataset, sync_langsmith_dataset
from prompt_checks.run_checks import main as checks_main
from src.orchestrator.prompt_registry import load_manifest
from src.orchestrator.schemas import BugIntent
from src.orchestrator.stage2_schemas import InvestigationSummary
from src.sandbox.results import ReproProof
from src.sandbox.script_validator import ValidatedScript

REPO_ROOT = Path(__file__).resolve().parent.parent


def test_all_check_datasets_load_with_unique_ids_and_valid_schemas() -> None:
    """All 4 JSONL datasets load cleanly, have unique IDs, and validate against stage schemas."""
    expected_counts = {
        "extract_bug_intent": 10,
        "classify_bug_diagnosis": 28,
        "generate_repro_script": 6,
        "investigate_codebase": 5,
    }
    for prompt_id in SUPPORTED_PROMPTS:
        cases = load_dataset(prompt_id)
        assert len(cases) == expected_counts[prompt_id]
        ids = [c.id for c in cases]
        assert len(ids) == len(set(ids)), f"Duplicate IDs in {prompt_id}"

        limited = load_dataset(prompt_id, limit=2)
        assert len(limited) == 2

        for case in cases:
            if prompt_id in ("classify_bug_diagnosis", "generate_repro_script", "investigate_codebase"):
                BugIntent.model_validate(case.inputs["intent"])
            if prompt_id in ("classify_bug_diagnosis", "generate_repro_script"):
                InvestigationSummary.model_validate(case.inputs["investigation"])
            if prompt_id == "classify_bug_diagnosis":
                ReproProof.model_validate(case.inputs["proof"])
            if prompt_id == "investigate_codebase":
                assert (REPO_ROOT / case.inputs["repo_path"]).is_dir()


def test_good_and_bad_pairs_differ_only_in_the_check() -> None:
    """Each bad case is its good twin with one wrong check, so a different answer can only come from that."""
    cases = {c.id: c.inputs for c in load_dataset("classify_bug_diagnosis") if "pair" in c.tags}
    good_ids = [i for i in cases if i.endswith("_good")]
    assert len(good_ids) == 10 and len(cases) == 20
    for good_id in good_ids:
        good, bad = cases[good_id], cases[good_id.removesuffix("good") + "bad"]
        assert good["intent"] == bad["intent"] and good["investigation"] == bad["investigation"]
        assert good["script"].splitlines()[:-1] == bad["script"].splitlines()[:-1]
        differs = {k for k in good["proof"] if good["proof"][k] != bad["proof"][k]}
        assert differs == {"error", "failing_statement"}
        for inputs in (good, bad):
            assert inputs["script"].splitlines()[inputs["proof"]["failing_line"] - 1].strip() == inputs["proof"]["failing_statement"]
            assert ValidatedScript(inputs["script"])


def test_deterministic_checks_pass_and_fail_expected_cases() -> None:
    """Deterministic checks catch contract regressions and pass valid outputs."""
    # 1. extract_bug_intent
    g_ok = check_case(
        "extract_bug_intent",
        {
            "status": "complete",
            "proceed_to_stage2": True,
            "intent": {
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
            "intent": {"is_bug_report": True, "page": "/", "missing_info": []},
        },
        {"is_bug_report": False, "expected_status": "not_a_bug"},
    )
    assert g_bad.passed is False
    assert g_bad.scores["is_bug_report_exact"] == 0.0
    assert g_bad.scores["status_exact"] == 0.0

    # 2. classify_bug_diagnosis
    c_ok = check_case(
        "classify_bug_diagnosis",
        {
            "status": "complete",
            "proceed_to_stage3": True,
            "diagnosis": {"reproduced": True, "triage_tag": "ui_functional", "confidence": 0.9},
        },
        {"reproduced": True, "allowed_tags": ["ui_functional"], "proceed_to_stage3": True, "min_confidence": 0.6},
    )
    assert c_ok.passed is True

    c_bad = check_case(
        "classify_bug_diagnosis",
        {
            "status": "complete",
            "proceed_to_stage3": True,
            "diagnosis": {"reproduced": True, "triage_tag": "unreproducible", "confidence": 0.4},
        },
        {"reproduced": False, "allowed_tags": ["unreproducible"], "proceed_to_stage3": False, "min_confidence": 0.6},
    )
    assert c_bad.passed is False
    assert c_bad.scores["gate_2b_proceed_exact"] == 0.0
    assert c_bad.scores["confidence_calibrated"] == 0.0

    # 3. generate_repro_script
    clean_code = (
        "from playwright.sync_api import expect\n"
        "def repro(page, target_url: str) -> None:\n"
        "    page.goto(target_url)\n"
        "    page.locator('#promo-code').fill('SAVE20')\n"
        "    page.locator('#apply-promo').click()\n"
        "    expect(page.locator('#total')).to_have_text('$80.00')\n"
    )
    r_ok = check_case(
        "generate_repro_script",
        {"summary": "Check promo", "code": clean_code},
        {"must_pass_ast": True, "must_use_expect": True, "forbid_blind_first": True, "expected_tokens": ["#total"]},
    )
    assert r_ok.passed is True

    bad_code = (
        "def repro(page, target_url: str) -> None:\n"
        "    page.goto(target_url)\n"
        "    page.wait_for_timeout(500)\n"
        "    page.locator('button').first.click()\n"
    )
    r_bad = check_case(
        "generate_repro_script",
        {"summary": "Bad script", "code": bad_code},
        {"must_pass_ast": True, "must_use_expect": True, "forbid_blind_first": True, "expected_tokens": ["#total"]},
    )
    assert r_bad.passed is False
    assert r_bad.scores["ast_valid"] == 0.0
    assert r_bad.scores["uses_expect"] == 0.0
    assert r_bad.scores["no_blind_first"] == 0.0
    assert r_bad.scores["token_hit"] == 0.0

    # 4. investigate_codebase (positive hit + negative clean escalation)
    i_pos = check_case(
        "investigate_codebase",
        {
            "status": "complete",
            "proceed_to_reproduce": True,
            "summary": {
                "findings": {
                    "guilty_files": ["/demo_app/server.py"],
                    "route": "/",
                    "selectors": ["#promo-code", "#total"],
                    "repro_hypothesis": "Apply SAVE20",
                },
                "reason": "Found promo handler.",
            },
        },
        {
            "expect_findings": True,
            "expected_files_any": ["server.py"],
            "expected_selectors_any": ["#total"],
            "expected_route": "/",
        },
    )
    assert i_pos.passed is True

    i_neg = check_case(
        "investigate_codebase",
        {
            "status": "escalated",
            "proceed_to_reproduce": False,
            "summary": {"findings": None, "reason": "No billing module in demo_app."},
        },
        {"expect_findings": False},
    )
    assert i_neg.passed is True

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
                "investigate_codebase": "v1",
                "generate_repro_script": "v1",
                "classify_bug_diagnosis": "v1",
            }
        ),
        encoding="utf-8",
    )
    for pid, stage, schema in [
        ("extract_bug_intent", "extract_intent", "BugIntent"),
        ("investigate_codebase", "investigate", "InvestigationSummary"),
        ("generate_repro_script", "reproduce", "ReproScript"),
        ("classify_bug_diagnosis", "classify", "DiagnosticReport"),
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
                    "intent": {
                        "is_bug_report": is_complete,
                        "page": "/checkout" if is_complete else "/",
                        "missing_info": [],
                    },
                }
            return {
                "status": "complete",
                "proceed_to_stage2": True,
                "intent": {
                    "is_bug_report": True,
                    "page": "/login" if "login" in text.lower() else "/checkout",
                    "missing_info": [],
                },
            }
        if prompt_id == "classify_bug_diagnosis":
            proof = inputs["proof"]
            repro = proof["outcome"] == "assertion_failed"
            return {
                "status": "complete" if repro else "escalated",
                "proceed_to_stage3": repro,
                "diagnosis": {"reproduced": repro, "triage_tag": "ui_functional" if repro else "unreproducible", "confidence": 0.9},
            }
        if prompt_id == "generate_repro_script":
            return {
                "summary": "Check UI",
                "code": (
                    "from playwright.sync_api import expect\n"
                    "def repro(page, target_url: str) -> None:\n"
                    "    page.goto(target_url)\n"
                    "    expect(page.locator('#total')).to_be_visible()\n"
                ),
            }
        return {
            "status": "complete",
            "proceed_to_reproduce": True,
            "summary": {
                "findings": {"guilty_files": ["server.py"], "route": "/", "selectors": ["#promo-code", "#total"], "repro_hypothesis": "x"},
                "reason": "found",
            },
        }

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
                            {"key": "pass", "score": 1.0, "comment": ""},
                            {"key": "status_exact", "score": 1.0},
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


def test_commands_do_not_load_env_when_called_from_tests(monkeypatch: pytest.MonkeyPatch) -> None:
    """Only `python -m ...` may read .env. Tests calling main() must never see real keys."""
    from prompt_checks import run_checks
    from src.orchestrator import cli

    for module in (run_checks, cli):
        monkeypatch.setattr(module, "load_dotenv", lambda *a, **k: pytest.fail("loaded .env"))
        with pytest.raises(SystemExit):
            module.main(["--help"])
