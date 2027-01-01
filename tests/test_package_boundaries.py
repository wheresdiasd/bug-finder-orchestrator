"""Dependencies go one way: the records use the orchestrator, which uses the sandbox, never the reverse."""

from __future__ import annotations

import ast
import json
import importlib.util
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).parent.parent
SANDBOX_FILES = sorted((ROOT / "src" / "sandbox").glob("*.py"))
SANDBOX_MODULES = ["src.sandbox" if f.stem == "__init__" else f"src.sandbox.{f.stem}" for f in SANDBOX_FILES]
FORBIDDEN = ("src.orchestrator", "src.records")
ORCHESTRATOR_FILES = sorted((ROOT / "src" / "orchestrator").rglob("*.py"))
# The bug finder hands over a FinishedRun. Only the recorder may decide what is saved, or that there was no answer.
RECORDS = "src.records"
# The runner image holds Python and these files only: no installed package and no other part of src.
RUNNER_FILES = ["check_spec.py", "launch.py", "runner_service.py"]
# The Playwright sandbox image holds Python, playwright and these files only.
SANDBOX_IMAGE_FILES = ["check_spec.py", "container_entry.py"]
RUNNER_CLIENT = "runner_client.py"
MISSING_EXIT = 3
# Import one module first in a clean interpreter, and name the package when one is absent.
IMPORT_CODE = (
    "import importlib, sys\n"
    "try:\n"
    "    importlib.import_module(sys.argv[1])\n"
    "except ModuleNotFoundError as exc:\n"
    "    print(exc.name)\n"
    f"    sys.exit({MISSING_EXIT})\n"
)


def _imported_names(source: str, package: str = "sandbox") -> set[str]:
    """Every module named by an import statement, at any depth, as an absolute dotted name."""
    found: set[str] = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            found.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            # A relative import inside src/<package> resolves against the src package.
            base = node.module or ""
            if node.level:
                base = ".".join(["src", package][: 3 - node.level] + ([base] if base else []))
            found.add(base)
            found.update(f"{base}.{alias.name}" for alias in node.names)
    return found


def _is_forbidden(name: str, forbidden: tuple[str, ...] = FORBIDDEN) -> bool:
    return any(name == root or name.startswith(root + ".") for root in forbidden)


@pytest.mark.parametrize("path", SANDBOX_FILES, ids=lambda p: p.name)
def test_sandbox_never_imports_the_orchestrator(path: Path) -> None:
    bad = sorted(name for name in _imported_names(path.read_text(encoding="utf-8")) if _is_forbidden(name))
    assert not bad, f"{path.name} imports {bad}; the sandbox must not depend on the orchestrator or the records."


@pytest.mark.parametrize("path", ORCHESTRATOR_FILES, ids=lambda p: p.name)
def test_the_orchestrator_never_imports_the_records(path: Path) -> None:
    names = _imported_names(path.read_text(encoding="utf-8"), "orchestrator")
    bad = sorted(name for name in names if _is_forbidden(name, (RECORDS,)))
    assert not bad, f"{path.name} imports {bad}; the bug finder must not depend on the recorder."


@pytest.mark.parametrize(
    "source",
    ["import src.records", "from src.records.record import NoAnswer", "from ..records import save", "from src import records"],
)
def test_the_records_import_check_catches_every_form(source: str) -> None:
    assert any(_is_forbidden(name, (RECORDS,)) for name in _imported_names(source, "orchestrator"))


@pytest.mark.parametrize(
    "source",
    [
        "import src.orchestrator",
        "import src.orchestrator.gates as g",
        "from src.orchestrator.stage2_schemas import BrowserRecord",
        "from src import orchestrator",
        "from .. import orchestrator",
        "from ..orchestrator.gates import RunResult",
        "def f():\n    from src.orchestrator import gates\n",
    ],
)
def test_the_import_check_catches_every_form(source: str) -> None:
    assert any(_is_forbidden(name) for name in _imported_names(source))


@pytest.fixture(scope="module")
def fresh_imports() -> dict[str, subprocess.Popen[str]]:
    """Start one fresh interpreter per sandbox module, all at once, so the wait is one import long."""
    return {
        module: subprocess.Popen(
            [sys.executable, "-c", IMPORT_CODE, module],
            cwd=ROOT,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        for module in SANDBOX_MODULES
    }


@pytest.mark.parametrize("module", SANDBOX_MODULES)
def test_sandbox_module_imports_first_in_a_fresh_process(
    module: str, fresh_imports: dict[str, subprocess.Popen[str]]
) -> None:
    process = fresh_imports[module]
    stdout, stderr = process.communicate(timeout=60)
    if process.returncode == MISSING_EXIT:
        missing = stdout.strip().split(".")[0]
        # Skip only when the package is truly absent here; a broken import of our own code must fail.
        if missing != "src" and importlib.util.find_spec(missing) is None:
            pytest.skip(f"{module} needs '{missing}', which is not installed on this host.")
    assert process.returncode == 0, f"import {module} failed in a fresh process:\n{stdout}{stderr}"


@pytest.mark.parametrize("name", [*RUNNER_FILES, RUNNER_CLIENT])
def test_the_runner_and_its_client_need_only_the_standard_library(name: str) -> None:
    """The socket's wire types live in launch.py because it is the one file that both images hold."""
    own = {f"src.sandbox.{Path(file).stem}" for file in RUNNER_FILES}
    source = (ROOT / "src" / "sandbox" / name).read_text(encoding="utf-8")
    roots = {node.module or "" for node in ast.walk(ast.parse(source)) if isinstance(node, ast.ImportFrom)}
    roots |= {alias.name for node in ast.walk(ast.parse(source)) if isinstance(node, ast.Import) for alias in node.names}
    outside = sorted(root for root in roots if root not in own and root.split(".")[0] not in sys.stdlib_module_names)
    assert not outside, f"{name} imports {outside}, which the runner image does not hold."
    # -S leaves out site-packages, so an installed package can't be found even by accident.
    done = subprocess.run(
        [sys.executable, "-S", "-c", f"import src.sandbox.{Path(name).stem}"], cwd=ROOT, capture_output=True, text=True
    )
    assert done.returncode == 0, done.stderr


def test_the_runner_image_copies_the_files_the_runner_imports() -> None:
    copied = (ROOT / "docker" / "runner" / "Dockerfile").read_text(encoding="utf-8")
    assert "src/sandbox/__init__.py" in copied
    assert all(f"src/sandbox/{name}" in copied for name in RUNNER_FILES)


@pytest.mark.parametrize("name", SANDBOX_IMAGE_FILES)
def test_the_sandbox_image_files_need_only_stdlib_and_playwright(name: str) -> None:
    own = {f"src.sandbox.{Path(file).stem}" for file in SANDBOX_IMAGE_FILES}
    source = (ROOT / "src" / "sandbox" / name).read_text(encoding="utf-8")
    roots = {node.module or "" for node in ast.walk(ast.parse(source)) if isinstance(node, ast.ImportFrom)}
    roots |= {alias.name for node in ast.walk(ast.parse(source)) if isinstance(node, ast.Import) for alias in node.names}
    outside = sorted(
        root
        for root in roots
        if root not in own
        and root.split(".")[0] not in sys.stdlib_module_names
        and root.split(".")[0] != "playwright"
    )
    assert not outside, f"{name} imports {outside}, which the sandbox image does not hold."


def test_the_sandbox_image_copies_the_files_container_entry_imports() -> None:
    copied = (ROOT / "docker" / "playwright-sandbox" / "Dockerfile").read_text(encoding="utf-8")
    assert "src/sandbox/__init__.py" in copied
    assert all(f"src/sandbox/{name}" in copied for name in SANDBOX_IMAGE_FILES)
    assert 'ENTRYPOINT ["python3", "-m", "src.sandbox.container_entry"]' in copied


# The recorder starts once per run, in a container with one CPU. These are slow to load and it uses none of them.
RECORDER_NEVER_LOADS = ("deepagents", "langchain", "langchain_core", "langgraph", "google.auth", "google.oauth2")
LOADED_CODE = "import json, sys\nimport src.records.save\nprint(json.dumps(sorted(sys.modules)))\n"


def test_the_recorder_loads_no_model_or_google_code() -> None:
    done = subprocess.run([sys.executable, "-c", LOADED_CODE], cwd=ROOT, capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr
    loaded = json.loads(done.stdout)
    heavy = sorted(name for name in loaded if _is_forbidden(name, RECORDER_NEVER_LOADS))
    assert not heavy, f"import src.records.save loads {heavy[:10]}; keep the recorder off the bug finder's model code."
    # Trace redaction is still set up first, by the package.
    assert "src.orchestrator.tracing" in loaded


def test_the_orchestrator_package_still_gives_its_names() -> None:
    import src.orchestrator as orchestrator

    for name in orchestrator.__all__:
        assert getattr(orchestrator, name) is not None
    with pytest.raises(AttributeError):
        _ = orchestrator.not_a_name
