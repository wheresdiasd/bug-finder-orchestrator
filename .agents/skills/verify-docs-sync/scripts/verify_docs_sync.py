#!/usr/bin/env python3
"""Verify live docs stay aligned with repository code contracts and paths."""

from __future__ import annotations

import argparse
import ast
import json
import re
import sys
from pathlib import Path
from typing import Any

LIVE_DOCS: tuple[str, ...] = (
    "README.md",
    "AGENTS.md",
    "docs/vps-sandbox-design.md",
    "docs/tech-stack.md",
)

SANDBOX_CONTRACT_DOCS: tuple[str, ...] = (
    "docs/vps-sandbox-design.md",
    "docs/tech-stack.md",
)

FORBIDDEN_STALE_STRINGS: tuple[str, ...] = (
    "STEP_HANDLERS",
    "ReproPlan",
    "MODAL_TOKEN_",
    "langchain>=0.3.0",
    "GEMINI.md",
)

_MD_LINK_RE = re.compile(r"!?\[[^\]]*\]\(([^)\s]+)(?:\s+\"[^\"]*\")?\)")
_BACKTICK_RE = re.compile(r"`([^`\n]+)`")
_KNOWN_FILE_SUFFIXES = (".md", ".py", ".toml", ".yaml", ".yml", ".json", ".env.example")
_SKIP_EXACT_TOKENS = frozenset({".env"})
_SKIP_PREFIXES = ("http://", "https://", "mailto:", "file://", "./bf")


def _read_text(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8")
    except OSError:
        return None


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


def _parse_module_constants(path: Path, names: tuple[str, ...]) -> dict[str, Any]:
    text = _read_text(path)
    if text is None:
        raise FileNotFoundError(f"Missing or unreadable file: {path}")
    tree = ast.parse(text, filename=str(path))
    wanted = set(names)
    found: dict[str, Any] = {}
    for node in tree.body:
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name) and target.id in wanted:
                    found[target.id] = ast.literal_eval(node.value)
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            if node.target.id in wanted and node.value is not None:
                found[node.target.id] = ast.literal_eval(node.value)
    return found


def _parse_enum_member(path: Path, enum_name: str, member_name: str) -> Any:
    text = _read_text(path)
    if text is None:
        raise FileNotFoundError(f"Missing or unreadable file: {path}")
    tree = ast.parse(text, filename=str(path))
    for node in tree.body:
        if isinstance(node, ast.ClassDef) and node.name == enum_name:
            for item in node.body:
                if isinstance(item, ast.Assign):
                    for target in item.targets:
                        if isinstance(target, ast.Name) and target.id == member_name:
                            return ast.literal_eval(item.value)
    raise KeyError(f"Could not find {enum_name}.{member_name} in {path}")


def check_relative_markdown_links(repo_root: Path) -> dict[str, Any]:
    findings: list[str] = []
    links_checked = 0

    for rel_doc in LIVE_DOCS:
        doc_path = repo_root / rel_doc
        text = _read_text(doc_path)
        if text is None:
            findings.append(f"Missing or unreadable doc: {rel_doc}")
            continue

        in_fence = False
        for lineno, line in enumerate(text.splitlines(), start=1):
            stripped = line.lstrip()
            if stripped.startswith("```"):
                in_fence = not in_fence
                continue
            if in_fence:
                continue

            for match in _MD_LINK_RE.finditer(line):
                raw_target = match.group(1).strip().strip("<>")
                if (
                    not raw_target
                    or raw_target.startswith("#")
                    or raw_target.startswith(("http://", "https://", "mailto:"))
                ):
                    continue
                target_path_str = raw_target.split("#", 1)[0]
                if not target_path_str:
                    continue
                links_checked += 1
                resolved = (doc_path.parent / target_path_str).resolve()
                if not resolved.exists():
                    findings.append(
                        f"{rel_doc}:{lineno}: broken relative link '{raw_target}' "
                        f"(resolved to {resolved})"
                    )

    return _make_result(
        "relative_markdown_links",
        not findings,
        findings,
        {"links_checked": links_checked},
    )


def check_forbidden_stale_strings(repo_root: Path) -> dict[str, Any]:
    findings: list[str] = []
    matches: list[dict[str, Any]] = []

    for rel_doc in LIVE_DOCS:
        doc_path = repo_root / rel_doc
        text = _read_text(doc_path)
        if text is None:
            findings.append(f"Missing or unreadable doc: {rel_doc}")
            continue

        for lineno, line in enumerate(text.splitlines(), start=1):
            for token in FORBIDDEN_STALE_STRINGS:
                if token in line:
                    matches.append(
                        {"doc": rel_doc, "line": lineno, "token": token, "text": line.strip()}
                    )
                    findings.append(f"{rel_doc}:{lineno}: stale string '{token}' | {line.strip()}")

    return _make_result(
        "forbidden_stale_strings",
        not findings,
        findings,
        {"matches": matches},
    )


def check_sandbox_contract_constants(repo_root: Path) -> dict[str, Any]:
    findings: list[str] = []
    details: dict[str, Any] = {}

    try:
        launch_consts = _parse_module_constants(
            repo_root / "src" / "sandbox" / "launch.py",
            ("DEFAULT_IDLE_TIMEOUT_SECONDS", "DEFAULT_MAX_TIMEOUT_SECONDS"),
        )
        idle_timeout = launch_consts["DEFAULT_IDLE_TIMEOUT_SECONDS"]
        max_timeout = launch_consts["DEFAULT_MAX_TIMEOUT_SECONDS"]

        entry_consts = _parse_module_constants(
            repo_root / "src" / "sandbox" / "container_entry.py",
            ("EXIT_BOUNDARY_BLOCKED",),
        )
        exit_boundary = entry_consts["EXIT_BOUNDARY_BLOCKED"]

        outcome_boundary = _parse_enum_member(
            repo_root / "src" / "sandbox" / "results.py",
            "ReproOutcome",
            "BOUNDARY_BLOCKED",
        )
    except (FileNotFoundError, KeyError, SyntaxError, ValueError) as exc:
        return _make_result("sandbox_contract_constants", False, [str(exc)])

    details["source_constants"] = {
        "DEFAULT_IDLE_TIMEOUT_SECONDS": idle_timeout,
        "DEFAULT_MAX_TIMEOUT_SECONDS": max_timeout,
        "EXIT_BOUNDARY_BLOCKED": exit_boundary,
        "ReproOutcome.BOUNDARY_BLOCKED": outcome_boundary,
    }

    idle_re = re.compile(rf"(?<!\d){re.escape(str(idle_timeout))}\s*(?:s|sec|seconds)\b|DEFAULT_IDLE_TIMEOUT_SECONDS\s*=\s*{re.escape(str(idle_timeout))}\b")
    max_re = re.compile(rf"(?<!\d){re.escape(str(max_timeout))}\s*(?:s|sec|seconds)\b|DEFAULT_MAX_TIMEOUT_SECONDS\s*=\s*{re.escape(str(max_timeout))}\b")
    boundary_re = re.compile(
        rf"`{re.escape(str(exit_boundary))}`[^\n]{{0,40}}`{re.escape(str(outcome_boundary))}`"
        rf"|{re.escape(str(exit_boundary))}\s*=\s*{re.escape(str(outcome_boundary))}"
    )

    for rel_doc in SANDBOX_CONTRACT_DOCS:
        text = _read_text(repo_root / rel_doc)
        if text is None:
            findings.append(f"Missing or unreadable doc: {rel_doc}")
            continue

        if not idle_re.search(text):
            findings.append(
                f"{rel_doc}: missing idle timeout matching src/sandbox/launch.py "
                f"(DEFAULT_IDLE_TIMEOUT_SECONDS = {idle_timeout})"
            )
        if not max_re.search(text):
            findings.append(
                f"{rel_doc}: missing max timeout matching src/sandbox/launch.py "
                f"(DEFAULT_MAX_TIMEOUT_SECONDS = {max_timeout})"
            )
        if not boundary_re.search(text):
            findings.append(
                f"{rel_doc}: missing exit code mapping matching container_entry.py/results.py "
                f"({exit_boundary} = {outcome_boundary})"
            )

    return _make_result("sandbox_contract_constants", not findings, findings, details)


def _extract_repo_path_candidate(token: str) -> str | None:
    candidate = token.strip()
    if not candidate or any(ch.isspace() for ch in candidate):
        return None
    if candidate in _SKIP_EXACT_TOKENS or candidate.startswith(_SKIP_PREFIXES):
        return None
    if candidate.startswith("-") or "*" in candidate or "<" in candidate or ">" in candidate:
        return None

    # Strip trailing :line or :line-line references if present
    normalized = re.sub(r":\d+(?:-\d+)?$", "", candidate)
    if normalized.startswith("./"):
        normalized = normalized[2:]

    looks_like_path = "/" in normalized or normalized.endswith(_KNOWN_FILE_SUFFIXES)
    if not looks_like_path:
        return None
    if normalized in _SKIP_EXACT_TOKENS or normalized.startswith(_SKIP_PREFIXES):
        return None
    return normalized


def check_agents_md_paths(repo_root: Path) -> dict[str, Any]:
    agents_path = repo_root / "AGENTS.md"
    text = _read_text(agents_path)
    if text is None:
        return _make_result("agents_md_paths", False, ["Missing or unreadable file: AGENTS.md"])

    findings: list[str] = []
    paths_checked: list[str] = []
    in_fence = False
    for lineno, line in enumerate(text.splitlines(), start=1):
        if line.lstrip().startswith("```"):
            in_fence = not in_fence
            continue
        if in_fence:
            continue
        for match in _BACKTICK_RE.finditer(line):
            candidate = _extract_repo_path_candidate(match.group(1))
            if candidate is None:
                continue
            paths_checked.append(candidate)
            if not (repo_root / candidate).exists():
                findings.append(f"AGENTS.md:{lineno}: referenced path does not exist: '{candidate}'")

    return _make_result(
        "agents_md_paths",
        not findings,
        findings,
        {"paths_checked": paths_checked},
    )


def run_all_checks(repo_root: Path) -> dict[str, Any]:
    checks = [
        check_relative_markdown_links(repo_root),
        check_forbidden_stale_strings(repo_root),
        check_sandbox_contract_constants(repo_root),
        check_agents_md_paths(repo_root),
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
        description="Verify live docs match repository code contracts, links, and AGENTS.md paths."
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
