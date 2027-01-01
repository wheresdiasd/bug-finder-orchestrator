"""Tests for the pr-human-review skill's scanner."""

import importlib.util
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).parents[1] / ".claude/skills/pr-human-review/scripts/review_points.py"
spec = importlib.util.spec_from_file_location("review_points", SCRIPT)
review_points = importlib.util.module_from_spec(spec)
spec.loader.exec_module(review_points)


def _areas(path: str, *lines: str, sign: str = "+") -> set[str]:
    changes = [review_points.Change(sign, i, text) for i, text in enumerate(lines, 1)]
    return {f["area"] for f in review_points.find_in_file(path, "M", changes)}


@pytest.mark.parametrize(("path", "line", "sign", "area"), [
    ("src/sandbox/docker_runner.py", "x = 1", "+", "Sandbox isolation"),
    ("src/sandbox/test_helper.py", "x = 1", "+", "Sandbox isolation"),
    ("compose.yaml", "  read_only: true", "-", "Sandbox isolation"),
    ("bf", "docker run -v /:/host x", "+", "Sandbox isolation"),
    (".dockerignore", "!.env", "+", "Sandbox isolation"),
    ("src/orchestrator/page_steps.py", "x = 1", "+", "Gates and permissions"),
    ("src/orchestrator/gates.py", "CODE_BUG_TAGS = frozenset(TriageTag)", "+", "Gates and permissions"),
    ("src/orchestrator/repo_agent.py", "x = 1", "-", "Gates and permissions"),
    (".github/workflows/ci.yml", "x", "+", "Safety checks"),
    ("check", "exit 0", "+", "Safety checks"),
    ("src/x.py", "import logging  # allowed: a library needs it; until 2027-01-31; approved by Diego", "+", "Rule exception"),
    ("prompt_checks/datasets/investigate_codebase.jsonl", "{}", "-", "Safety checks"),
    ("tests/conftest.py", "collect_ignore = []", "+", "Safety checks"),
    ("tests/test_protections.py", "    assert x", "-", "Safety checks"),
    ("tests/test_x.py", "@pytest.mark.skip", "+", "Safety checks"),
    ("config/models.env", "CLASSIFY_MODEL=ollama:tiny", "+", "Environment file"),
    ("src/orchestrator/prompts/classify_bug_diagnosis/v2.md", "Be nice", "+", "Model or prompt"),
    ("src/orchestrator/stage2_prompts.py", "x", "+", "Model or prompt"),
    ("pyproject.toml", "x", "+", "Dependencies"),
])
def test_flags_sensitive_changes(path: str, line: str, sign: str, area: str) -> None:
    assert area in _areas(path, line, sign=sign)


@pytest.mark.parametrize(("path", "line"), [
    ("src/orchestrator/inputs.py", "total = price + tax"),
    ("src/orchestrator/state.py", "validate(code)"),
    ("docs/guide.md", "Never use pytest.mark.skip here"),
    ("tests/test_x.py", "    assert total == 80"),
    ("src/new.py", "API_KEY = os.getenv(name)"),
])
def test_ignores_ordinary_changes(path: str, line: str) -> None:
    assert _areas(path, line) == set()


@pytest.mark.parametrize(("path", "template"), [
    ("docs/guide.md", 'api_key = "{}"'),
    ("compose.yaml", "  LANGSMITH_API_KEY: {}"),
    (".env.staging", "DB_PASSWORD={}"),
])
def test_secret_value_is_never_printed(path: str, template: str) -> None:
    value = "abcd1234" * 3
    changes = [review_points.Change("+", 1, template.format(value))]
    findings = review_points.find_in_file(path, "M", changes)
    assert "Possible secret" in {f["area"] for f in findings}
    assert value not in str(findings)


def test_scan_reports_line_numbers_moves_and_only_branch_changes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def git(*args: str) -> None:
        subprocess.run(
            ["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", "-c", "commit.gpgsign=false", *args],
            cwd=tmp_path, check=True, capture_output=True,
        )

    monkeypatch.chdir(tmp_path)
    git("init", "-b", "main")
    git("config", "diff.interHunkContext", "5")
    (tmp_path / "src/sandbox").mkdir(parents=True)
    (tmp_path / "src/sandbox/run.py").write_text("x = 1\n")
    (tmp_path / "app.py").write_text("a = 1\nb = 2\n")
    git("add", ".")
    git("commit", "-m", "base")
    git("checkout", "-b", "feature")
    git("mv", "src/sandbox/run.py", "moved.py")
    (tmp_path / "app.py").write_text("a = 0\nb = 2\nAPI_KEY = 'abcd1234abcd1234'\n")
    git("add", ".")
    git("commit", "-m", "change")
    git("checkout", "main")
    (tmp_path / "pyproject.toml").write_text("[project]\n")
    git("add", ".")
    git("commit", "-m", "unrelated work on main")

    found = {(f["area"], f["file"]): f for f in review_points.scan("main", "feature")["findings"]}
    assert set(found) == {("Possible secret", "app.py"), ("Sandbox isolation", "src/sandbox/run.py")}
    assert found["Possible secret", "app.py"]["lines"][0]["line"] == 3


def test_upsert_twice_equals_once_and_keeps_the_rest() -> None:
    once = review_points.upsert("## Summary\nHello", "first")
    assert review_points.upsert(once, "first") == once
    updated = review_points.upsert(once + "\nFooter\n", "second")
    assert "first" not in updated
    assert updated.count(review_points.START) == 1
    assert updated.startswith("## Summary\nHello") and updated.endswith("Footer\n")


def test_upsert_refuses_broken_markers() -> None:
    with pytest.raises(ValueError):
        review_points.upsert(review_points.START, "text")


@pytest.mark.parametrize(("section", "passed"), [
    ("- `bf:3` and `src/sandbox/a.py`", True),
    ("- `bf:3` only", False),
    (None, False),
])
def test_check_needs_every_flagged_file_in_the_section(
    section: str | None, passed: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    findings = [{"area": "Sandbox isolation", "file": f, "why": "w"} for f in ("bf", "src/sandbox/a.py")]
    monkeypatch.setattr(review_points, "scan", lambda base, head: {"files_changed": 5, "findings": findings})
    # Mentioning a file outside the section must not count.
    body = "Touches `src/sandbox/a.py`"
    if section:
        body = review_points.upsert(body, section)
    event = {"pull_request": {"base": {"sha": "a"}, "head": {"sha": "b"}, "body": body}}
    report, ok = review_points.check(event)
    assert ok is passed
    assert ("does not cover" in report) is not passed
