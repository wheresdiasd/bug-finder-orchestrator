#!/usr/bin/env python3
"""Verify trusted host/Compose startup boundary for the sandbox Turnstile stand-in toggle."""

from __future__ import annotations

import argparse
import ast
import json
import re
import sys
from pathlib import Path
from typing import Any

EXPECTED_FIELDS: frozenset[str] = frozenset({"action", "run_id", "attempt", "script"})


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


def _is_settings_get_turnstile(node: ast.AST) -> bool:
    if not isinstance(node, ast.Call):
        return False
    if not isinstance(node.func, ast.Attribute) or node.func.attr != "get":
        return False
    if not isinstance(node.func.value, ast.Name) or node.func.value.id != "settings":
        return False
    if not node.args:
        return False
    first = node.args[0]
    return isinstance(first, ast.Constant) and first.value == "BF_TURNSTILE_STAND_IN"


def _is_turnstile_eq_one(node: ast.AST) -> bool:
    if not isinstance(node, ast.Compare) or len(node.ops) != 1 or len(node.comparators) != 1:
        return False
    if not isinstance(node.ops[0], ast.Eq):
        return False
    left, right = node.left, node.comparators[0]
    is_left_get = _is_settings_get_turnstile(left) and isinstance(right, ast.Constant) and right.value == "1"
    is_right_get = _is_settings_get_turnstile(right) and isinstance(left, ast.Constant) and left.value == "1"
    return is_left_get or is_right_get


def _is_os_getenv_turnstile(node: ast.AST) -> bool:
    if not isinstance(node, ast.Call):
        return False
    if not isinstance(node.func, ast.Attribute) or node.func.attr != "getenv":
        return False
    if not isinstance(node.func.value, ast.Name) or node.func.value.id != "os":
        return False
    if not node.args:
        return False
    first = node.args[0]
    return isinstance(first, ast.Constant) and first.value == "BF_TURNSTILE_STAND_IN"


def _is_required_environ_lookup(node: ast.AST) -> bool:
    """Detect os.environ['BF_TURNSTILE_STAND_IN'] or tuple/list containing it inside a dictcomp over os.environ[k]."""
    if isinstance(node, ast.Subscript):
        if (
            isinstance(node.value, ast.Attribute)
            and isinstance(node.value.value, ast.Name)
            and node.value.value.id == "os"
            and node.value.attr == "environ"
            and isinstance(node.slice, ast.Constant)
            and node.slice.value == "BF_TURNSTILE_STAND_IN"
        ):
            return True
    if isinstance(node, ast.DictComp):
        uses_environ_sub = any(
            isinstance(sub, ast.Subscript)
            and isinstance(sub.value, ast.Attribute)
            and isinstance(sub.value.value, ast.Name)
            and sub.value.value.id == "os"
            and sub.value.attr == "environ"
            for sub in ast.walk(node.value)
        )
        if uses_environ_sub:
            for gen in node.generators:
                for sub in ast.walk(gen.iter):
                    if isinstance(sub, ast.Constant) and sub.value == "BF_TURNSTILE_STAND_IN":
                        return True
    return False


def check_runner_service_toggle(repo_root: Path) -> dict[str, Any]:
    path = repo_root / "src" / "sandbox" / "runner_service.py"
    text = _read_text(path)
    if text is None:
        return _make_result("runner_service_toggle", False, [f"Missing or unreadable file: {path}"])

    try:
        tree = ast.parse(text, filename=str(path))
    except SyntaxError as exc:
        return _make_result("runner_service_toggle", False, [f"Failed to parse {path}: {exc}"])

    findings: list[str] = []
    build_calls = 0
    hardcoded_true = False
    settings_driven = False

    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            func_name = (
                node.func.id
                if isinstance(node.func, ast.Name)
                else node.func.attr
                if isinstance(node.func, ast.Attribute)
                else None
            )
            if func_name == "build_docker_command":
                build_calls += 1
                kw = next((k for k in node.keywords if k.arg == "turnstile_stand_in"), None)
                if kw is None:
                    findings.append(
                        f"src/sandbox/runner_service.py:{node.lineno}: build_docker_command call missing turnstile_stand_in keyword"
                    )
                elif isinstance(kw.value, ast.Constant) and kw.value.value is True:
                    hardcoded_true = True
                    findings.append(
                        f"src/sandbox/runner_service.py:{kw.lineno}: build_docker_command hardcodes turnstile_stand_in=True"
                    )
                elif _is_turnstile_eq_one(kw.value):
                    settings_driven = True
                else:
                    findings.append(
                        f"src/sandbox/runner_service.py:{kw.lineno}: turnstile_stand_in must be settings.get('BF_TURNSTILE_STAND_IN') == '1'"
                    )

    if build_calls == 0:
        findings.append("src/sandbox/runner_service.py: no build_docker_command call found")

    main_fn = next(
        (node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == "main"),
        None,
    )
    loaded_optionally_in_main = False
    required_in_main = False
    if main_fn is None:
        findings.append("src/sandbox/runner_service.py: missing main() function")
    else:
        for node in ast.walk(main_fn):
            if _is_os_getenv_turnstile(node):
                loaded_optionally_in_main = True
            if _is_required_environ_lookup(node):
                required_in_main = True
        if not loaded_optionally_in_main:
            findings.append(
                "src/sandbox/runner_service.py: main() must optionally load BF_TURNSTILE_STAND_IN via os.getenv('BF_TURNSTILE_STAND_IN', '')"
            )
        if required_in_main:
            findings.append(
                "src/sandbox/runner_service.py: main() must not require BF_TURNSTILE_STAND_IN via os.environ[...]"
            )

    return _make_result(
        "runner_service_toggle",
        not findings,
        findings,
        {
            "build_docker_command_calls": build_calls,
            "hardcoded_true": hardcoded_true,
            "settings_driven": settings_driven,
            "loaded_optionally_in_main": loaded_optionally_in_main,
            "required_in_main": required_in_main,
        },
    )


def check_runner_service_fields(repo_root: Path) -> dict[str, Any]:
    path = repo_root / "src" / "sandbox" / "runner_service.py"
    text = _read_text(path)
    if text is None:
        return _make_result("runner_service_fields", False, [f"Missing or unreadable file: {path}"])

    try:
        tree = ast.parse(text, filename=str(path))
    except SyntaxError as exc:
        return _make_result("runner_service_fields", False, [f"Failed to parse {path}: {exc}"])

    fields_values: list[set[str]] = []
    findings: list[str] = []
    for node in tree.body:
        target_names: list[str] = []
        value: ast.AST | None = None
        if isinstance(node, ast.Assign):
            target_names = [t.id for t in node.targets if isinstance(t, ast.Name)]
            value = node.value
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            target_names = [node.target.id]
            value = node.value
        if "FIELDS" in target_names:
            if not isinstance(value, ast.Set) or not all(
                isinstance(elt, ast.Constant) and isinstance(elt.value, str) for elt in value.elts
            ):
                findings.append(
                    f"src/sandbox/runner_service.py:{node.lineno}: FIELDS must be a literal set of strings"
                )
            else:
                fields_values.append({elt.value for elt in value.elts})  # type: ignore[union-attr]

    if not fields_values and not findings:
        findings.append("src/sandbox/runner_service.py: FIELDS constant not found")
    elif len(fields_values) > 1:
        findings.append("src/sandbox/runner_service.py: multiple FIELDS definitions found")
    elif fields_values:
        actual = fields_values[0]
        if actual != EXPECTED_FIELDS:
            findings.append(
                f"src/sandbox/runner_service.py: FIELDS is {sorted(actual)}, expected {sorted(EXPECTED_FIELDS)}"
            )

    return _make_result(
        "runner_service_fields",
        not findings,
        findings,
        {"fields": sorted(fields_values[0]) if len(fields_values) == 1 else None},
    )


def _extract_runner_env_lines(compose_text: str) -> dict[str, str]:
    """Extract KEY: VALUE pairs under services.runner.environment without external YAML deps."""
    lines = compose_text.splitlines()
    in_services = False
    in_runner = False
    in_env = False
    services_indent = -1
    runner_indent = -1
    env_indent = -1
    env_entries: dict[str, str] = {}

    for raw in lines:
        stripped = raw.strip()
        if not stripped or stripped.startswith("#"):
            continue
        indent = len(raw) - len(raw.lstrip(" "))

        if not in_services:
            if stripped == "services:":
                in_services = True
                services_indent = indent
            continue

        if indent <= services_indent:
            break

        if not in_runner:
            if stripped == "runner:":
                in_runner = True
                runner_indent = indent
            continue

        if indent <= runner_indent:
            break

        if not in_env:
            if stripped == "environment:":
                in_env = True
                env_indent = indent
            continue

        if indent <= env_indent:
            break

        if ":" in stripped:
            key, val = stripped.split(":", 1)
            env_entries[key.strip()] = val.strip()

    return env_entries


def check_compose_runner_env(repo_root: Path) -> dict[str, Any]:
    path = repo_root / "compose.yaml"
    text = _read_text(path)
    if text is None:
        return _make_result("compose_runner_env", False, [f"Missing or unreadable file: {path}"])

    findings: list[str] = []
    if "_MODEL" in text:
        findings.append("compose.yaml: contains forbidden '_MODEL' override")

    runner_env = _extract_runner_env_lines(text)
    turnstile_val = runner_env.get("BF_TURNSTILE_STAND_IN")
    if turnstile_val is None:
        findings.append("compose.yaml: services.runner.environment is missing BF_TURNSTILE_STAND_IN")
    elif not re.fullmatch(r"\$\{BF_TURNSTILE_STAND_IN:-1\}", turnstile_val):
        findings.append(
            f"compose.yaml: services.runner.environment.BF_TURNSTILE_STAND_IN is '{turnstile_val}', expected '${{BF_TURNSTILE_STAND_IN:-1}}'"
        )

    return _make_result(
        "compose_runner_env",
        not findings,
        findings,
        {
            "has_model_override": "_MODEL" in text,
            "runner_bf_turnstile_stand_in": turnstile_val,
        },
    )


def check_container_safety_tests(repo_root: Path) -> dict[str, Any]:
    path = repo_root / "tests" / "test_container_safety.py"
    text = _read_text(path)
    if text is None:
        return _make_result("container_safety_tests", False, [f"Missing or unreadable file: {path}"])

    try:
        tree = ast.parse(text, filename=str(path))
    except SyntaxError as exc:
        return _make_result("container_safety_tests", False, [f"Failed to parse {path}: {exc}"])

    findings: list[str] = []

    has_env_key_test = "BF_TURNSTILE_STAND_IN" in text
    has_env_flag_assertion = "BF_TURNSTILE_STAND_IN=1" in text
    has_zero_case = bool(re.search(r"""["']BF_TURNSTILE_STAND_IN["']\s*:\s*["']0["']""", text))
    has_one_case = bool(re.search(r"""["']BF_TURNSTILE_STAND_IN["']\s*:\s*["']1["']""", text))

    has_socket_refusal_test = False
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            func_name = (
                node.func.id
                if isinstance(node.func, ast.Name)
                else node.func.attr
                if isinstance(node.func, ast.Attribute)
                else None
            )
            if func_name == "_request" and any(kw.arg == "turnstile_stand_in" for kw in node.keywords):
                has_socket_refusal_test = True
                break
        if isinstance(node, ast.Dict):
            for key in node.keys:
                if isinstance(key, ast.Constant) and key.value == "turnstile_stand_in":
                    has_socket_refusal_test = True
                    break

    if not has_env_key_test or not has_env_flag_assertion:
        findings.append(
            "tests/test_container_safety.py: must assert BF_TURNSTILE_STAND_IN=1 propagation for runner settings"
        )
    if not has_one_case:
        findings.append(
            "tests/test_container_safety.py: must test BF_TURNSTILE_STAND_IN set to '1'"
        )
    if not has_zero_case:
        findings.append(
            "tests/test_container_safety.py: must test BF_TURNSTILE_STAND_IN set to '0'"
        )
    if not has_socket_refusal_test:
        findings.append(
            "tests/test_container_safety.py: must test that socket payloads containing turnstile_stand_in are refused"
        )

    return _make_result(
        "container_safety_tests",
        not findings,
        findings,
        {
            "has_env_key_test": has_env_key_test,
            "has_env_flag_assertion": has_env_flag_assertion,
            "has_one_case": has_one_case,
            "has_zero_case": has_zero_case,
            "has_socket_refusal_test": has_socket_refusal_test,
        },
    )


def run_all_checks(repo_root: Path) -> dict[str, Any]:
    checks = [
        check_runner_service_toggle(repo_root),
        check_runner_service_fields(repo_root),
        check_compose_runner_env(repo_root),
        check_container_safety_tests(repo_root),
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
        description="Verify trusted startup-env control of the sandbox Turnstile stand-in toggle."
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
