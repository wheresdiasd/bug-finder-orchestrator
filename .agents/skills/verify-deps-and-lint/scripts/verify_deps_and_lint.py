#!/usr/bin/env python3
"""Verify CI lint (ruff), locked pip-audit wiring, and optional-dependency hygiene."""

from __future__ import annotations

import argparse
import ast
import json
import re
import sys
import tomllib
from pathlib import Path
from typing import Any

_REQ_NAME_RE = re.compile(r"^\s*([A-Za-z0-9][A-Za-z0-9._-]*)")


def _read_text(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8")
    except OSError:
        return None


def _normalize_pkg_name(raw_req: str) -> str | None:
    match = _REQ_NAME_RE.match(raw_req)
    if not match:
        return None
    return re.sub(r"[-_.]+", "-", match.group(1)).lower()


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


def _load_pyproject(repo_root: Path) -> tuple[dict[str, Any] | None, str | None]:
    pyproject_path = repo_root / "pyproject.toml"
    text = _read_text(pyproject_path)
    if text is None:
        return None, f"Missing or unreadable file: {pyproject_path}"
    try:
        return tomllib.loads(text), None
    except tomllib.TOMLDecodeError as exc:
        return None, f"Failed to parse {pyproject_path}: {exc}"


def check_ruff_and_audit_dev_config(repo_root: Path) -> dict[str, Any]:
    data, err = _load_pyproject(repo_root)
    if err is not None or data is None:
        return _make_result("ruff_and_audit_dev_config", False, [err or "Failed to load pyproject.toml"])

    findings: list[str] = []

    tool_section = data.get("tool")
    ruff_section = tool_section.get("ruff") if isinstance(tool_section, dict) else None
    ruff_lint = ruff_section.get("lint") if isinstance(ruff_section, dict) else None
    has_ruff_lint = isinstance(ruff_lint, dict) and bool(ruff_lint)
    if not has_ruff_lint:
        findings.append("pyproject.toml: missing non-empty [tool.ruff.lint] table.")

    dep_groups = data.get("dependency-groups")
    dev_group = dep_groups.get("dev") if isinstance(dep_groups, dict) else None
    dev_pkgs: set[str] = set()
    if isinstance(dev_group, list):
        for item in dev_group:
            if isinstance(item, str):
                pkg = _normalize_pkg_name(item)
                if pkg:
                    dev_pkgs.add(pkg)
    else:
        findings.append("pyproject.toml: missing [dependency-groups] dev list.")

    for required in ("ruff", "pip-audit"):
        if required not in dev_pkgs:
            findings.append(f"pyproject.toml: missing '{required}' in [dependency-groups] dev.")

    return _make_result(
        "ruff_and_audit_dev_config",
        not findings,
        findings,
        {
            "has_ruff_lint": has_ruff_lint,
            "dev_packages": sorted(dev_pkgs),
        },
    )


def check_no_duplicate_optional_deps(repo_root: Path) -> dict[str, Any]:
    data, err = _load_pyproject(repo_root)
    if err is not None or data is None:
        return _make_result("no_duplicate_optional_deps", False, [err or "Failed to load pyproject.toml"])

    project = data.get("project")
    if not isinstance(project, dict):
        return _make_result("no_duplicate_optional_deps", False, ["pyproject.toml: missing [project] table."])

    raw_deps = project.get("dependencies", [])
    core_pkgs: set[str] = set()
    if isinstance(raw_deps, list):
        for item in raw_deps:
            if isinstance(item, str):
                pkg = _normalize_pkg_name(item)
                if pkg:
                    core_pkgs.add(pkg)

    optional_deps = project.get("optional-dependencies", {})
    findings: list[str] = []
    duplicates: list[dict[str, str]] = []
    if isinstance(optional_deps, dict):
        for extra_name, items in optional_deps.items():
            if not isinstance(items, list):
                continue
            for item in items:
                if not isinstance(item, str):
                    continue
                pkg = _normalize_pkg_name(item)
                if pkg and pkg in core_pkgs:
                    duplicates.append({"extra": str(extra_name), "package": pkg, "spec": item})
                    findings.append(
                        f"pyproject.toml [project.optional-dependencies.{extra_name}]: "
                        f"duplicates core dependency '{pkg}' ({item})"
                    )

    return _make_result(
        "no_duplicate_optional_deps",
        not findings,
        findings,
        {
            "core_count": len(core_pkgs),
            "duplicates": duplicates,
        },
    )


def check_ci_ruff_and_locked_pip_audit(repo_root: Path) -> dict[str, Any]:
    workflow_path = repo_root / ".github" / "workflows" / "tests.yml"
    text = _read_text(workflow_path)
    if text is None:
        return _make_result(
            "ci_ruff_and_locked_pip_audit",
            False,
            [f"Missing or unreadable file: {workflow_path}"],
        )

    active_lines: list[str] = []
    for raw_line in text.splitlines():
        stripped = raw_line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        active_lines.append(stripped)
    active_text = "\n".join(active_lines)

    findings: list[str] = []

    has_ruff_check = bool(re.search(r"\bruff\s+check\b", active_text))
    if not has_ruff_check:
        findings.append(".github/workflows/tests.yml: missing `ruff check` step.")

    uses_uvx_pip_audit = bool(re.search(r"\buvx\b[^\n]*\bpip-audit\b", active_text))
    if uses_uvx_pip_audit:
        findings.append(
            ".github/workflows/tests.yml: uses bare `uvx pip-audit`; use locked dev `pip-audit` against exported requirements."
        )

    has_locked_export = bool(
        re.search(r"\buv\s+export\b[^\n]*(--frozen|--locked)", active_text)
    )
    if not has_locked_export:
        findings.append(
            ".github/workflows/tests.yml: missing locked `uv export` (`--frozen` or `--locked`) step for pip-audit."
        )

    pip_audit_lines = [line for line in active_lines if re.search(r"\bpip-audit\b", line)]
    has_pip_audit_req = any(
        re.search(r"\bpip-audit\b[^\n]*(\s-r\s|\s--requirement(?:\s|=))", line)
        for line in pip_audit_lines
    )
    if not pip_audit_lines:
        findings.append(".github/workflows/tests.yml: missing `pip-audit` step.")
    elif not has_pip_audit_req:
        findings.append(
            ".github/workflows/tests.yml: `pip-audit` must audit exported requirements via `-r` / `--requirement`."
        )

    return _make_result(
        "ci_ruff_and_locked_pip_audit",
        not findings,
        findings,
        {
            "has_ruff_check": has_ruff_check,
            "uses_uvx_pip_audit": uses_uvx_pip_audit,
            "has_locked_export": has_locked_export,
            "has_pip_audit_req": has_pip_audit_req,
        },
    )


def _parse_docstring_provider_defaults(docstring: str) -> tuple[dict[str, str] | None, str | None]:
    lines = docstring.splitlines()
    header_idx: int | None = None
    for idx, line in enumerate(lines):
        if "Prefix" in line and "Default dep?" in line:
            header_idx = idx
            break
    if header_idx is None or header_idx + 1 >= len(lines):
        return None, "Could not locate provider table header ('Prefix' / 'Default dep?') in module docstring."

    sep_line = lines[header_idx + 1]
    spans = [(m.start(), m.end()) for m in re.finditer(r"-{2,}", sep_line)]
    if len(spans) < 4:
        return None, f"Expected at least 4 separator columns in provider table, found {len(spans)}."

    col_slices: list[tuple[int, int | None]] = []
    for idx, (start, _end) in enumerate(spans):
        next_start = spans[idx + 1][0] if idx + 1 < len(spans) else None
        col_slices.append((start, next_start))

    header_line = lines[header_idx]
    headers = [header_line[s:e].strip().lower() for s, e in col_slices]
    try:
        prefix_col = headers.index("prefix")
        default_col = headers.index("default dep?")
    except ValueError as exc:
        return None, f"Provider table missing expected column header: {exc}"

    prefix_defaults: dict[str, str] = {}
    for line in lines[header_idx + 2 :]:
        if not line.strip():
            break
        cells = [line[s:e].strip() for s, e in col_slices]
        prefix = cells[prefix_col].rstrip(":")
        default_dep = cells[default_col].lower()
        if prefix:
            prefix_defaults[prefix] = default_dep

    if not prefix_defaults:
        return None, "Provider table in module docstring contains no data rows."
    return prefix_defaults, None


def _extract_optional_provider_extras(tree: ast.Module) -> tuple[dict[str, str] | None, str | None]:
    for node in tree.body:
        value_node: ast.expr | None = None
        if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            if node.target.id == "OPTIONAL_PROVIDER_EXTRAS":
                value_node = node.value
        elif isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name) and target.id == "OPTIONAL_PROVIDER_EXTRAS":
                    value_node = node.value
                    break
        if value_node is not None:
            try:
                evaluated = ast.literal_eval(value_node)
            except (ValueError, SyntaxError) as exc:
                return None, f"Could not statically evaluate OPTIONAL_PROVIDER_EXTRAS: {exc}"
            if not isinstance(evaluated, dict):
                return None, "OPTIONAL_PROVIDER_EXTRAS is not a dict literal."
            return {str(k): str(v) for k, v in evaluated.items()}, None
    return None, "Could not find OPTIONAL_PROVIDER_EXTRAS in src/orchestrator/models.py."


def check_optional_provider_extras_alignment(repo_root: Path) -> dict[str, Any]:
    models_path = repo_root / "src" / "orchestrator" / "models.py"
    text = _read_text(models_path)
    if text is None:
        return _make_result(
            "optional_provider_extras_alignment",
            False,
            [f"Missing or unreadable file: {models_path}"],
        )

    try:
        tree = ast.parse(text, filename=str(models_path))
    except SyntaxError as exc:
        return _make_result(
            "optional_provider_extras_alignment",
            False,
            [f"Failed to parse {models_path}: {exc}"],
        )

    docstring = ast.get_docstring(tree, clean=False)
    if not docstring:
        return _make_result(
            "optional_provider_extras_alignment",
            False,
            ["src/orchestrator/models.py has no module docstring."],
        )

    prefix_defaults, table_err = _parse_docstring_provider_defaults(docstring)
    if table_err is not None or prefix_defaults is None:
        return _make_result("optional_provider_extras_alignment", False, [table_err or "Failed to parse table."])

    extras_map, extras_err = _extract_optional_provider_extras(tree)
    if extras_err is not None or extras_map is None:
        return _make_result("optional_provider_extras_alignment", False, [extras_err or "Failed to parse extras."])

    conflicts: list[dict[str, str]] = []
    findings: list[str] = []
    for provider, extra in extras_map.items():
        if prefix_defaults.get(provider) == "yes":
            conflicts.append({"provider": provider, "extra": extra, "default_dep": "yes"})
            findings.append(
                f"src/orchestrator/models.py: OPTIONAL_PROVIDER_EXTRAS['{provider}']='{extra}' "
                f"conflicts with docstring table marking '{provider}:' as Default dep?=yes"
            )

    return _make_result(
        "optional_provider_extras_alignment",
        not conflicts,
        findings,
        {
            "optional_provider_extras": extras_map,
            "conflicts": conflicts,
        },
    )


def run_all_checks(repo_root: Path) -> dict[str, Any]:
    checks = [
        check_ruff_and_audit_dev_config(repo_root),
        check_no_duplicate_optional_deps(repo_root),
        check_ci_ruff_and_locked_pip_audit(repo_root),
        check_optional_provider_extras_alignment(repo_root),
    ]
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
        description="Verify CI lint (ruff), locked pip-audit wiring, and optional-dependency hygiene."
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
    args = parser.parse_args(argv)

    repo_root = Path(args.repo_root).resolve()
    report = run_all_checks(repo_root)

    if args.json:
        print(json.dumps(report, indent=2))
    else:
        print(format_text_report(report))

    return 0 if report["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
