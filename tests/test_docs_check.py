"""Tests for the verify-docs-sync skill's checks of the links and code names in the docs."""

import importlib.util
import re
from pathlib import Path
from typing import get_args

import pytest

from src.orchestrator import finished_run, schemas, stage2_schemas
from src.orchestrator.gates import NoBugReason
from src.records import record
from src.sandbox import results

ROOT = Path(__file__).parents[1]
SCRIPT = ROOT / ".agents/skills/verify-docs-sync/scripts/check_docs.py"
spec = importlib.util.spec_from_file_location("check_docs", SCRIPT)
check_docs = importlib.util.module_from_spec(spec)
spec.loader.exec_module(check_docs)


def test_every_page_passes_the_docs_check(capsys: pytest.CaptureFixture[str]) -> None:
    passed = check_docs.main(["--repo-root", str(ROOT)]) == 0
    assert passed, capsys.readouterr().out


def test_every_page_is_checked_without_a_list() -> None:
    pages = {str(page.relative_to(ROOT)) for page in check_docs.tracked_pages(ROOT)}
    assert {"AGENTS.md", "README.md", "docs/execution-topology.md", ".agents/skills/verify-docs-sync/SKILL.md"} <= pages
    assert not any("/prompts/" in page for page in pages), "an old prompt version keeps the names of its time"


def _findings(tmp_path: Path, text: str) -> list[str]:
    page = tmp_path / "page.md"
    page.write_text(text, encoding="utf-8")
    return [f.split("page.md:")[1].split(" is ")[0] for f in check_docs.check_code_names([page], ROOT)["findings"]]


def test_a_name_that_is_not_in_the_code_is_reported(tmp_path: Path) -> None:
    text = (
        "`BrowserRecord` and `Step.action` exist, and so do `test_event_log_hides_keys` and BF_COPIES.\n"
        "`PagePlan`, bug_proven and `ReproProof.outcome` left the code. `BrowserRecrod` was never in it.\n"
        "```mermaid\nplan[\"Plan (PagePlan)\"]\n```\n"
        "```python\nx = OnlyInAnExample\n```\n"
        "Up to 500 MiB in `30s`. See https://example.com/NotAName.\n"
    )
    assert _findings(tmp_path, text) == [
        "2: `PagePlan`", "2: `bug_proven`", "2: `ReproProof`", "2: `BrowserRecrod`", "4: `PagePlan`",
    ]


def test_a_page_says_which_names_are_not_ours(tmp_path: Path) -> None:
    text = "<!-- Not in our code: HostConfig, BrowserRecord -->\nDocker calls it `HostConfig`.\n"
    assert _findings(tmp_path, text) == [" `BrowserRecord`"], "a listed name that is in the code must leave the list"


def test_the_contract_diagrams_show_the_real_fields() -> None:
    page = (ROOT / "docs/contracts.md").read_text(encoding="utf-8")
    drawn = {
        name: re.findall(r"^\s+(\w+):", body, re.MULTILINE)
        for name, body in re.findall(r"^    class (\w+) \{\n(.*?)^    \}", page, re.MULTILINE | re.DOTALL)
    }
    modules = (schemas, stage2_schemas, results, finished_run, record)
    models = {name: next(m for m in modules if hasattr(m, name)) for name in drawn}
    assert drawn == {name: list(getattr(module, name).model_fields) for name, module in models.items()}
    found = {
        "ReportSummary", "CheckPlan", "BrowserRecord", "CodeQuote",
        "StepUse", "ModelTokens", "StoppedAfterReading", "Tested", "Crashed",
        "FinishedRun", "Place", "FileRef", "NoAnswer", "RunRecord",
    }
    assert found <= set(drawn), "the test must find the diagrams"


def test_the_stop_diagram_shows_every_reason_without_a_bug() -> None:
    page = (ROOT / "docs/contracts.md").read_text(encoding="utf-8")
    diagram = page.split("## Why a run stops")[1].split("\n## ")[0]
    assert [reason for reason in get_args(NoBugReason) if f'"{reason}"' not in diagram] == []


def test_a_plain_word_in_a_contract_page_is_a_real_name(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    text = "The outcome is `pased`.\n"
    assert _findings(tmp_path, text) == []
    monkeypatch.setattr(check_docs, "CONTRACT_PAGES", (str(tmp_path / "page.md"),))
    assert _findings(tmp_path, text) == ["1: `pased`"]
