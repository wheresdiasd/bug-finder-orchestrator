"""Checks of the repository itself: one command runs everything, and no check is left for someone to remember."""

import importlib.util
import ipaddress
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


# A home folder, a server's name at our host, or an address on the internet. The parts keep this file from matching itself.
PRIVATE = re.compile(r"/(?:home|Users)/\w[\w.-]*/|[\w-]+\.hstgr\.(?:cloud|io)|(?<![\w.])(?:\d{1,3}\.){3}\d{1,3}(?![\w.])")


def _private_details(text: str) -> list[str]:
    found = PRIVATE.findall(text)
    return [item for item in found if not re.fullmatch(r"[\d.]+", item) or _is_public_address(item)]


def _is_public_address(item: str) -> bool:
    try:
        return ipaddress.ip_address(item).is_global
    except ValueError:
        return False


def test_no_file_names_a_private_folder_or_server() -> None:
    """This repository is public. Docs named our server and home folders twice, and both times they were removed later."""
    done = subprocess.run(["git", "ls-files", "-z"], cwd=ROOT, capture_output=True, text=True, check=True)
    findings: list[str] = []
    for name in filter(None, done.stdout.split("\0")):
        path = ROOT / name
        if not path.is_file() or name == "uv.lock":
            continue
        for number, line in enumerate(path.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
            findings += [f"{name}:{number}: {item}" for item in _private_details(line)]
    assert not findings, "use $HOME or a path from the repository's root, and leave out servers:\n" + "\n".join(findings)


@pytest.mark.parametrize(
    ("text", "hidden"),
    [
        ("saved in /" + "home/dev/.local/share", True),
        ("open /" + "Users/someone/notes", True),
        ("runs on srv1." + "hstgr.cloud", True),
        ("ssh to 8.8." + "8.8 first", True),
        ("saved in $HOME/.local/share", False),
        ("the site at http://127.0.0.1:5173/ and version 1.2.3", False),
    ],
)
def test_the_private_details_check_finds_each_kind(text: str, hidden: bool) -> None:
    assert bool(_private_details(text)) is hidden


@pytest.mark.parametrize("broken", ["ruff", "mypy", "pip-audit", "pytest", "export", "sync", None])
def test_the_command_fails_when_any_check_fails(tmp_path: Path, broken: str | None) -> None:
    fake = tmp_path / "uv"
    fake.write_text(f'#!/bin/sh\ncase " $* " in *" {broken} "*) exit 1 ;; esac\n', encoding="utf-8")
    fake.chmod(0o755)
    done = subprocess.run([ROOT / "check"], env={"PATH": f"{tmp_path}:/usr/bin:/bin"}, capture_output=True, timeout=10)
    assert done.returncode == (1 if broken else 0)
