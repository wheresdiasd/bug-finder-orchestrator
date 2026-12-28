#!/usr/bin/env python3
"""Verify sandbox entrypoint hygiene: no legacy runner/repro_checkout, single sync_playwright."""

from __future__ import annotations

import argparse
import ast
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

LEGACY_FILES: tuple[str, ...] = (
    "src/sandbox/runner.py",
    "src/sandbox/repro_checkout.py",
)

SCAN_DIRS: tuple[str, ...] = (
    "src",
    "tests",
    "docker",
    "prompt_checks",
)

ALLOWED_SYNC_PLAYWRIGHT_FILE = "src/sandbox/container_entry.py"

SKIP_DIR_NAMES: frozenset[str] = frozenset(
    {"__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache", ".git", ".venv", "node_modules"}
)

# Match exact legacy symbols without colliding with runner_client, runner_service, or run_reproduce.
LEGACY_REF_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("src.sandbox.runner", re.compile(r"(?<![A-Za-z0-9_])src\.sandbox\.runner(?![A-Za-z0-9_])")),
    ("from src.sandbox import runner", re.compile(r"\bfrom\s+src\.sandbox\s+import\b[^#\n]*\brunner\b")),
    ("src/sandbox/runner.py", re.compile(r"src/sandbox/runner\.py(?![A-Za-z0-9_])")),
    ("run_repro", re.compile(r"\brun_repro\b")),
    ("repro_checkout", re.compile(r"\brepro_checkout\b")),
)


def _read_text(path: Path) -> str | None:
    try:
        data = path.read_bytes()
    except OSError:
        return None
    if b"\x00" in data:
        return None
    return data.decode("utf-8", errors="replace")


def _make_result(
    name: str,
    passed: bool,
    findings: list[str],
    details: dict[str, Any] | None = None,
) -> dict[str, Any]:
    result: dict[str, Any] = {
        "name": name,
        "passed": passed,
        "findings": findings,
    }
    if details is not None:
        result["details"] = details
    return result


def check_legacy_files_absent(repo_root: Path) -> dict[str, Any]:
    present: list[str] = []
    findings: list[str] = []
    for rel in LEGACY_FILES:
        if (repo_root / rel).exists():
            present.append(rel)
            findings.append(f"Legacy file still exists: {rel}")
    return _make_result(
        "legacy_files_absent",
        not present,
        findings,
        {"present_legacy_files": present},
    )


def _iter_scan_files(repo_root: Path) -> list[Path]:
    files: list[Path] = []
    for scan_dir in SCAN_DIRS:
        root = repo_root / scan_dir
        if not root.exists():
            continue
        for path in sorted(root.rglob("*")):
            if not path.is_file():
                continue
            if any(part in SKIP_DIR_NAMES for part in path.relative_to(repo_root).parts):
                continue
            files.append(path)
    return files


def check_no_legacy_references(repo_root: Path) -> dict[str, Any]:
    matches: list[dict[str, Any]] = []
    findings: list[str] = []
    scanned_files = _iter_scan_files(repo_root)

    for path in scanned_files:
        text = _read_text(path)
        if text is None:
            continue
        rel = path.relative_to(repo_root).as_posix()
        for lineno, line in enumerate(text.splitlines(), start=1):
            hit_labels = [label for label, pattern in LEGACY_REF_PATTERNS if pattern.search(line)]
            if hit_labels:
                matches.append({"file": rel, "line": lineno, "labels": hit_labels, "text": line.strip()})
                findings.append(f"{rel}:{lineno}: {', '.join(hit_labels)} | {line.strip()}")

    return _make_result(
        "no_legacy_references",
        not matches,
        findings,
        {"files_scanned": len(scanned_files), "matches": matches},
    )


def _imports_sync_playwright(tree: ast.AST) -> list[int]:
    lines: list[int] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name == "sync_playwright" or alias.name.endswith(".sync_playwright"):
                    lines.append(node.lineno)
        elif isinstance(node, ast.ImportFrom):
            module = node.module or ""
            if module == "sync_playwright" or module.endswith(".sync_playwright"):
                lines.append(node.lineno)
                continue
            for alias in node.names:
                if alias.name == "sync_playwright":
                    lines.append(node.lineno)
    return sorted(set(lines))


def check_single_sync_playwright_entrypoint(repo_root: Path) -> dict[str, Any]:
    src_root = repo_root / "src"
    if not src_root.is_dir():
        return _make_result(
            "single_sync_playwright_entrypoint",
            False,
            [f"Missing src/ directory under {repo_root}"],
        )

    findings: list[str] = []
    offenders: list[dict[str, Any]] = []
    allowed_found = False

    for path in sorted(src_root.rglob("*.py")):
        if any(part in SKIP_DIR_NAMES for part in path.relative_to(repo_root).parts):
            continue
        rel = path.relative_to(repo_root).as_posix()
        text = _read_text(path)
        if text is None:
            findings.append(f"Unreadable Python file: {rel}")
            continue
        try:
            tree = ast.parse(text, filename=rel)
        except SyntaxError as exc:
            findings.append(f"{rel}:{exc.lineno}: SyntaxError while parsing ({exc.msg})")
            continue

        import_lines = _imports_sync_playwright(tree)
        if rel == ALLOWED_SYNC_PLAYWRIGHT_FILE:
            allowed_found = bool(import_lines)
        elif import_lines:
            offenders.append({"file": rel, "lines": import_lines})
            lines_str = ", ".join(str(n) for n in import_lines)
            findings.append(f"{rel}: imports sync_playwright on line(s) {lines_str}")

    if not (repo_root / ALLOWED_SYNC_PLAYWRIGHT_FILE).is_file():
        findings.append(f"Expected entrypoint missing: {ALLOWED_SYNC_PLAYWRIGHT_FILE}")
    elif not allowed_found:
        findings.append(f"{ALLOWED_SYNC_PLAYWRIGHT_FILE} does not import sync_playwright")

    return _make_result(
        "single_sync_playwright_entrypoint",
        not findings,
        findings,
        {"allowed_entrypoint": ALLOWED_SYNC_PLAYWRIGHT_FILE, "offenders": offenders},
    )


def _call_targets_name(node: ast.Call, name: str) -> bool:
    if isinstance(node.func, ast.Name):
        return node.func.id == name
    if isinstance(node.func, ast.Attribute):
        return node.func.attr == name
    return False


def check_repro_runner_test_uses_container_entry(repo_root: Path) -> dict[str, Any]:
    rel = "tests/test_repro_runner.py"
    test_path = repo_root / rel
    text = _read_text(test_path)
    if text is None:
        return _make_result(
            "repro_runner_test_uses_container_entry",
            False,
            [f"Missing or unreadable test file: {rel}"],
        )

    try:
        tree = ast.parse(text, filename=rel)
    except SyntaxError as exc:
        return _make_result(
            "repro_runner_test_uses_container_entry",
            False,
            [f"{rel}:{exc.lineno}: SyntaxError ({exc.msg})"],
        )

    imports_container_entry = False
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module == "src.sandbox.container_entry":
            if any(alias.name == "run_container_repro" for alias in node.names):
                imports_container_entry = True
        elif isinstance(node, ast.ImportFrom) and node.module == "src.sandbox":
            if any(alias.name == "container_entry" for alias in node.names):
                imports_container_entry = True
        elif isinstance(node, ast.Import):
            if any(alias.name == "src.sandbox.container_entry" for alias in node.names):
                imports_container_entry = True

    calling_tests: list[str] = []
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith("test_"):
            if any(isinstance(sub, ast.Call) and _call_targets_name(sub, "run_container_repro") for sub in ast.walk(node)):
                calling_tests.append(node.name)

    findings: list[str] = []
    if not imports_container_entry:
        findings.append(f"{rel} does not import run_container_repro from src.sandbox.container_entry")
    if not calling_tests:
        findings.append(f"{rel} has no test_* function calling run_container_repro")

    return _make_result(
        "repro_runner_test_uses_container_entry",
        not findings,
        findings,
        {
            "imports_container_entry": imports_container_entry,
            "calling_tests": calling_tests,
        },
    )


def check_pytest_repro_runner(repo_root: Path) -> dict[str, Any]:
    uv_bin = shutil.which("uv")
    if uv_bin:
        cmd = [uv_bin, "run", "--directory", str(repo_root), "pytest", "-q", "tests/test_repro_runner.py"]
    else:
        cmd = [sys.executable, "-m", "pytest", "-q", "tests/test_repro_runner.py"]

    proc = subprocess.run(cmd, cwd=repo_root, capture_output=True, text=True, check=False)
    output = (proc.stdout + ("\n" + proc.stderr if proc.stderr else "")).strip()
    findings: list[str] = []
    if proc.returncode != 0:
        findings.append(f"pytest failed with exit code {proc.returncode}")
        for line in output.splitlines()[-15:]:
            if line.strip():
                findings.append(line)

    return _make_result(
        "pytest_repro_runner",
        proc.returncode == 0,
        findings,
        {"command": cmd, "returncode": proc.returncode, "output": output},
    )


def run_all_checks(repo_root: Path, *, run_pytest: bool = False) -> dict[str, Any]:
    checks = [
        check_legacy_files_absent(repo_root),
        check_no_legacy_references(repo_root),
        check_single_sync_playwright_entrypoint(repo_root),
        check_repro_runner_test_uses_container_entry(repo_root),
    ]
    if run_pytest:
        checks.append(check_pytest_repro_runner(repo_root))
    return {
        "repo_root": str(repo_root),
        "ok": all(c["passed"] for c in checks),
        "checks": checks,
    }


def format_text_report(report: dict[str, Any]) -> str:
    lines: list[str] = []
    for check in report["checks"]:
        status = "PASS" if check["passed"] else "FAIL"
        lines.append(f"[{status}] {check['name']}")
        for finding in check["findings"]:
            lines.append(f"  - {finding}")
    passed_count = sum(1 for c in report["checks"] if c["passed"])
    total_count = len(report["checks"])
    overall = "PASS" if report["ok"] else "FAIL"
    lines.append(f"Summary: {overall} ({passed_count}/{total_count} checks passed)")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Verify sandbox entrypoint hygiene and container_entry test migration."
    )
    parser.add_argument(
        "--repo-root",
        default=".",
        help="Path to the repository root (default: current directory).",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Emit structured JSON instead of text summary.",
    )
    parser.add_argument(
        "--run-pytest",
        action="store_true",
        help="Also run pytest on tests/test_repro_runner.py.",
    )
    args = parser.parse_args(argv)

    repo_root = Path(args.repo_root).resolve()
    report = run_all_checks(repo_root, run_pytest=args.run_pytest)

    if args.json:
        print(json.dumps(report, indent=2))
    else:
        print(format_text_report(report))

    return 0 if report["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
