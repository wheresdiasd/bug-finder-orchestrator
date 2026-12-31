"""Tests for the verify-docs-sync skill's checks of the links, retired names and code names in the docs."""

import importlib.util
import re
from pathlib import Path
from typing import get_args

from src.orchestrator import schemas, stage2_schemas
from src.orchestrator.gates import NoBugReason
from src.sandbox import results

ROOT = Path(__file__).parents[1]
SCRIPT = ROOT / ".agents/skills/verify-docs-sync/scripts/check_docs.py"
spec = importlib.util.spec_from_file_location("check_docs", SCRIPT)
check_docs = importlib.util.module_from_spec(spec)
spec.loader.exec_module(check_docs)


def test_no_page_has_a_broken_link() -> None:
    pages = [ROOT / page for page in check_docs.DEFAULT_DOCS]
    assert check_docs.check_links_and_anchors(pages, ROOT)["findings"] == []


def test_no_page_has_a_retired_name() -> None:
    pages = [ROOT / page for page in check_docs.DEFAULT_DOCS]
    assert check_docs.check_stale_terms(pages, ROOT)["findings"] == []


def test_the_contract_pages_name_only_types_and_tests_that_exist() -> None:
    pages = [ROOT / page for page in check_docs.CODE_NAME_DOCS]
    assert check_docs.check_code_names(pages, ROOT)["findings"] == []
    named = {name for page in pages for name in check_docs.TYPE_NAME_RE.findall(page.read_text(encoding="utf-8"))}
    assert {"BrowserRecord", "QuoteCheckedCode", "RunResult"} <= named, "the check must find the names it compares"


def test_a_name_that_left_the_code_is_reported(tmp_path: Path) -> None:
    # Written in two parts, because the check counts every word in tests/ as a test that exists.
    gone_test = "test_no_" + "such_test"
    page = tmp_path / "page.md"
    page.write_text(
        "`BrowserRecord` and `Step.action` exist, and so does `test_event_log_hides_keys`.\n"
        f"`ReproProff` and `{gone_test}` do not.\n"
        "```python\nx = `OnlyInAnExample`\n```\n"
        "`BF_RUNS_DIR`, `stop_reason` and `Field required` are not type names.\n",
        encoding="utf-8",
    )
    result = check_docs.check_code_names([page], ROOT)
    assert result["passed"] is False
    assert [finding.split(": ", 1)[1] for finding in result["findings"]] == [
        "`ReproProff` is not in the code",
        f"`{gone_test}` is not in the code",
    ]
    assert all(":2: " in finding for finding in result["findings"])


def test_the_contract_diagrams_show_the_real_fields() -> None:
    page = (ROOT / "docs/contracts.md").read_text(encoding="utf-8")
    drawn = {
        name: re.findall(r"^\s+(\w+):", body, re.MULTILINE)
        for name, body in re.findall(r"^    class (\w+) \{\n(.*?)^    \}", page, re.MULTILINE | re.DOTALL)
    }
    models = {name: next(m for m in (schemas, stage2_schemas, results) if hasattr(m, name)) for name in drawn}
    assert drawn == {name: list(getattr(module, name).model_fields) for name, module in models.items()}
    assert {"ReportSummary", "CheckPlan", "BrowserRecord", "CodeQuote"} <= set(drawn), "the test must find the diagrams"


def test_the_stop_diagram_shows_every_reason_without_a_bug() -> None:
    page = (ROOT / "docs/contracts.md").read_text(encoding="utf-8")
    diagram = page.split("## Why a run stops")[1].split("\n## ")[0]
    assert [reason for reason in get_args(NoBugReason) if f'"{reason}"' not in diagram] == []
