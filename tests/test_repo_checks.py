"""Checks of the repository itself: one command runs everything, and no check is left for someone to remember."""

import importlib.util
import re
import subprocess
from pathlib import Path
from types import ModuleType

import pytest
import yaml

ROOT = Path(__file__).parent.parent
MODEL_CHECK = ".agents/skills/verify-model-presets/scripts/verify_model_presets.py"


def _load(script: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(Path(script).stem, ROOT / script)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_the_model_names_and_their_settings_agree(capsys: pytest.CaptureFixture[str]) -> None:
    passed = _load(MODEL_CHECK).main(["--repo-root", str(ROOT)]) == 0
    assert passed, capsys.readouterr().out


def test_github_runs_only_the_command_that_people_run() -> None:
    workflow = yaml.safe_load((ROOT / ".github/workflows/tests.yml").read_text(encoding="utf-8"))
    commands = [step["run"] for step in workflow["jobs"]["tests"]["steps"] if "run" in step]
    assert commands == ["./check"], "add a new check to ./check, so that it also runs before a push"


def test_every_skill_script_is_run_by_a_test() -> None:
    """A check that only a skill mentions runs when someone remembers it, and its copy in a test goes stale."""
    files = subprocess.run(["git", "ls-files", ".agents", ".claude"], cwd=ROOT, capture_output=True, text=True, check=True)
    scripts = [name for name in files.stdout.splitlines() if name.endswith(".py")]
    tests = "\n".join(path.read_text(encoding="utf-8") for path in (ROOT / "tests").glob("test_*.py"))
    assert MODEL_CHECK in scripts, "the test must find the scripts it compares"
    unused = [name for name in scripts if not re.search(rf"[\"/]{re.escape(Path(name).name)}\"", tests)]
    assert not unused, f"run {unused} from a test in tests/, or delete it"
