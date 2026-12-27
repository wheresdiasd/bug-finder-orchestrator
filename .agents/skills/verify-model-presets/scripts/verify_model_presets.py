#!/usr/bin/env python3
"""Verify model preset hygiene across models.py, config/models.env, and .env.example."""

from __future__ import annotations

import argparse
import ast
import json
import re
import sys
from pathlib import Path
from typing import Any

RETIRED_MODEL_IDS: tuple[str, ...] = (
    "moonshot-v1-8k",
    "moonshot-v1-32k",
    "llama-3.3-70b-versatile",
    "gpt-4.1",
    "claude-haiku-4-5",
    "claude-sonnet-4-6",
)

DISABLE_SENTINELS: frozenset[str] = frozenset({"none", "off", "false", "disabled", "0"})

REQUIRED_ENV_EXAMPLE_VARS: tuple[str, ...] = (
    "PLAYWRIGHT_SANDBOX_IMAGE",
    "PLAYWRIGHT_DOCKER_NETWORK",
)

_RETIRED_PATTERN = re.compile(
    r"(?<![A-Za-z0-9-])("
    + "|".join(re.escape(model_id) for model_id in RETIRED_MODEL_IDS)
    + r")(?![A-Za-z0-9_])"
)


def _read_text(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8")
    except OSError:
        return None


def _make_result(name: str, passed: bool, findings: list[str], details: dict[str, Any] | None = None) -> dict[str, Any]:
    result: dict[str, Any] = {
        "name": name,
        "passed": passed,
        "findings": findings,
    }
    if details is not None:
        result["details"] = details
    return result


def check_retired_presets(repo_root: Path) -> dict[str, Any]:
    models_path = repo_root / "src" / "orchestrator" / "models.py"
    text = _read_text(models_path)
    if text is None:
        return _make_result(
            "retired_presets",
            False,
            [f"Missing or unreadable file: {models_path}"],
        )

    matches: list[dict[str, Any]] = []
    findings: list[str] = []
    for lineno, line in enumerate(text.splitlines(), start=1):
        found_ids = list(dict.fromkeys(m.group(1) for m in _RETIRED_PATTERN.finditer(line)))
        if found_ids:
            matches.append({"line": lineno, "ids": found_ids, "text": line.strip()})
            findings.append(f"src/orchestrator/models.py:{lineno}: {', '.join(found_ids)} | {line.strip()}")

    return _make_result("retired_presets", not matches, findings, {"matches": matches})


def check_docstring_table_consistency(repo_root: Path) -> dict[str, Any]:
    models_path = repo_root / "src" / "orchestrator" / "models.py"
    text = _read_text(models_path)
    if text is None:
        return _make_result(
            "docstring_table_consistency",
            False,
            [f"Missing or unreadable file: {models_path}"],
        )

    try:
        tree = ast.parse(text, filename=str(models_path))
    except SyntaxError as exc:
        return _make_result(
            "docstring_table_consistency",
            False,
            [f"Failed to parse {models_path}: {exc}"],
        )

    docstring = ast.get_docstring(tree, clean=False)
    if not docstring:
        return _make_result(
            "docstring_table_consistency",
            False,
            ["src/orchestrator/models.py has no module docstring."],
        )

    lines = docstring.splitlines()
    header_idx: int | None = None
    for idx, line in enumerate(lines):
        if "Install command" in line and "Default dep?" in line:
            header_idx = idx
            break

    if header_idx is None or header_idx + 1 >= len(lines):
        return _make_result(
            "docstring_table_consistency",
            False,
            ["Could not locate provider table header ('Install command' / 'Default dep?') in module docstring."],
        )

    sep_line = lines[header_idx + 1]
    spans = [(m.start(), m.end()) for m in re.finditer(r"-{2,}", sep_line)]
    if len(spans) < 4:
        return _make_result(
            "docstring_table_consistency",
            False,
            [f"Expected at least 4 separator columns in provider table, found {len(spans)}."],
        )

    # Derive column starts from the separator line so single-space gaps between
    # cell values (e.g. "uv sync --extra bedrock no") stay in separate columns.
    col_slices: list[tuple[int, int | None]] = []
    for idx, (start, _end) in enumerate(spans):
        next_start = spans[idx + 1][0] if idx + 1 < len(spans) else None
        col_slices.append((start, next_start))

    header_line = lines[header_idx]
    headers = [header_line[s:e].strip().lower() for s, e in col_slices]
    try:
        provider_col = 0
        prefix_col = headers.index("prefix") if "prefix" in headers else 1
        install_col = headers.index("install command")
        default_col = headers.index("default dep?")
    except ValueError as exc:
        return _make_result(
            "docstring_table_consistency",
            False,
            [f"Provider table missing expected column header: {exc}"],
        )

    conflicts: list[dict[str, str]] = []
    findings: list[str] = []
    rows_checked = 0
    for line in lines[header_idx + 2 :]:
        if not line.strip():
            break
        cells = [line[s:e].strip() for s, e in col_slices]
        provider = cells[provider_col]
        prefix = cells[prefix_col]
        install_cmd = cells[install_col]
        default_dep = cells[default_col]
        rows_checked += 1
        if default_dep.lower() == "yes" and "uv sync --extra" in install_cmd:
            conflicts.append(
                {
                    "provider": provider,
                    "prefix": prefix,
                    "install_command": install_cmd,
                    "default_dep": default_dep,
                }
            )
            findings.append(
                f"{provider} ({prefix}): Default dep?='{default_dep}' conflicts with Install command='{install_cmd}'"
            )

    if rows_checked == 0:
        return _make_result(
            "docstring_table_consistency",
            False,
            ["Provider table in module docstring contains no data rows."],
        )

    return _make_result(
        "docstring_table_consistency",
        not conflicts,
        findings,
        {"rows_checked": rows_checked, "conflicts": conflicts},
    )


def _strip_matching_quotes(value: str) -> str:
    if len(value) >= 2 and value[0] == value[-1] and value[0] in {"'", '"'}:
        return value[1:-1]
    return value


def check_config_models_env_alignment(repo_root: Path) -> dict[str, Any]:
    env_path = repo_root / "config" / "models.env"
    models_path = repo_root / "src" / "orchestrator" / "models.py"
    env_text = _read_text(env_path)
    models_text = _read_text(models_path)

    missing_findings: list[str] = []
    if env_text is None:
        missing_findings.append(f"Missing or unreadable file: {env_path}")
    if models_text is None:
        missing_findings.append(f"Missing or unreadable file: {models_path}")
    if missing_findings:
        return _make_result("config_models_env_alignment", False, missing_findings)

    assert env_text is not None and models_text is not None

    findings: list[str] = []
    entries_checked: list[dict[str, Any]] = []
    for lineno, raw_line in enumerate(env_text.splitlines(), start=1):
        stripped = raw_line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if "=" not in stripped:
            findings.append(f"config/models.env:{lineno}: malformed line (missing '='): {stripped}")
            continue

        key, raw_value = stripped.split("=", 1)
        key = key.strip()
        value = _strip_matching_quotes(raw_value.strip())
        if value.lower() in DISABLE_SENTINELS:
            continue

        if ":" not in value:
            findings.append(f"config/models.env:{lineno}: {key}={value} is not in provider:model format")
            entries_checked.append({"line": lineno, "key": key, "value": value, "retired": [], "in_models_py": False})
            continue

        retired_ids = list(dict.fromkeys(m.group(1) for m in _RETIRED_PATTERN.finditer(value)))
        spec_pattern = re.compile(r"(?<![A-Za-z0-9_:])" + re.escape(value) + r"(?![A-Za-z0-9_.:/-])")
        in_models_py = bool(spec_pattern.search(models_text))

        entries_checked.append(
            {
                "line": lineno,
                "key": key,
                "value": value,
                "retired": retired_ids,
                "in_models_py": in_models_py,
            }
        )

        if retired_ids:
            findings.append(
                f"config/models.env:{lineno}: {key}={value} uses retired model ID(s): {', '.join(retired_ids)}"
            )
        if not in_models_py:
            findings.append(
                f"config/models.env:{lineno}: {key}={value} not found as an exact preset in src/orchestrator/models.py"
            )

    return _make_result(
        "config_models_env_alignment",
        not findings,
        findings,
        {"entries_checked": entries_checked},
    )


def check_env_example_sync(repo_root: Path) -> dict[str, Any]:
    env_example_path = repo_root / ".env.example"
    text = _read_text(env_example_path)
    if text is None:
        return _make_result(
            "env_example_sync",
            False,
            [f"Missing or unreadable file: {env_example_path}"],
        )

    findings: list[str] = []
    modal_lines: list[dict[str, Any]] = []
    for lineno, line in enumerate(text.splitlines(), start=1):
        if "MODAL_TOKEN_" in line:
            modal_lines.append({"line": lineno, "text": line.strip()})
            findings.append(f".env.example:{lineno}: stale MODAL_TOKEN_ reference | {line.strip()}")

    present_vars: dict[str, bool] = {}
    for var_name in REQUIRED_ENV_EXAMPLE_VARS:
        pattern = re.compile(rf"^\s*#?\s*{re.escape(var_name)}\s*=", re.MULTILINE)
        found = bool(pattern.search(text))
        present_vars[var_name] = found
        if not found:
            findings.append(f".env.example: missing documentation for {var_name}")

    mentions_models_env = "config/models.env" in text
    if not mentions_models_env:
        findings.append(".env.example: missing mention of config/models.env")

    return _make_result(
        "env_example_sync",
        not findings,
        findings,
        {
            "modal_token_lines": modal_lines,
            "required_vars": present_vars,
            "mentions_config_models_env": mentions_models_env,
        },
    )


def run_all_checks(repo_root: Path) -> dict[str, Any]:
    checks = [
        check_retired_presets(repo_root),
        check_docstring_table_consistency(repo_root),
        check_config_models_env_alignment(repo_root),
        check_env_example_sync(repo_root),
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
        description="Verify model preset hygiene across models.py, config/models.env, and .env.example."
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
