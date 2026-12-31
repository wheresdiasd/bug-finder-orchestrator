#!/usr/bin/env python3
"""Verify links, stale terms, em dashes and code names in the current documentation."""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any
from urllib.parse import unquote

DEFAULT_DOCS: tuple[str, ...] = (
    "AGENTS.md",
    "README.md",
    "docs/README.md",
    "docs/product.md",
    "docs/contracts.md",
    "docs/change-a-contract.md",
    "docs/testing.md",
    "docs/feature_map.template.md",
    "demo_app/feature_map.md",
    "docs/vps-sandbox-design.md",
    "docs/execution-topology.md",
    "docs/tech-stack.md",
    "docs/try-the-page-first.md",
)

# Names that left the code. Matched as whole words, so `bug_proven` does not match `bug_proven_exact`.
RETIRED_NAMES: tuple[str, ...] = (
    "bug_proven", "not_reproduced", "proof_does_not_match_report", "guilty_files", "ConfirmedCause",
    "ReproProof", "WayResult", "ReproOutcome", "boundary_blocked", "BOUNDARY_BLOCKED", "BoundaryType",
    "blocking_boundary", "Stage1Result", "Stage2Result", "exploratory_fallback", "EXPLORATORY_FALLBACK",
    "escalated", "ESCALATED", "diagnosis_round", "with_cause", "PLAN_FIX", "plan_fix_failed",
    "FIX_VERIFY", "fix_verify_failed", "UI_TO_CLIENT", "ui_to_client", "CLIENT_TO_BACKEND",
    "client_to_backend", "proceed_to_stage3",
    "BugIntent", "PagePlan", "DiagnosticReport", "ProofMatch", "proof_match", "same_failure", "SAME_FAILURE",
    "different_failure", "DIFFERENT_FAILURE", "CodeCause",
    "IntentInputs", "IntentExpected", "IntentAnswer", "DiagnosisInputs", "DiagnosisExpected", "DiagnosisAnswer",
    "build_classify_diagnosis_messages", "build_page_plan_messages",
    "ValidatedScript", "InvalidScriptError", "validate_repro_script", "write_script", "script_validator",
)
STALE_TERMS_RE = re.compile(
    r"\brunner\.py\b|repro_checkout\.py|srv2261724\.hstgr\.cloud|repro_exec\.py|STEP_HANDLERS|v1\.58\.0"
    rf"|\b(?:{'|'.join(RETIRED_NAMES)})\b"
)
EM_DASH = "\u2014"

# The pages whose code names are compared with the code. Other pages also name libraries' types.
CODE_NAME_DOCS: tuple[str, ...] = ("docs/contracts.md", "docs/change-a-contract.md")
# A whole code span that is a capitalized name, such as `BrowserRecord` or `Step.action`, or a test name.
TYPE_NAME_RE = re.compile(r"`([A-Z][A-Za-z0-9]*[a-z][A-Za-z0-9]*)(?:\.\w+)*`")
TEST_NAME_RE = re.compile(r"`(test_\w+)`")

FENCE_RE = re.compile(r"^\s*(`{3,}|~{3,})")
INLINE_CODE_RE = re.compile(r"`+[^`]*`+")
HEADING_RE = re.compile(r"^(#{1,6})\s+(.+?)\s*#*\s*$")
MD_LINK_RE = re.compile(r"(?<!!)\[[^\]]*\]\(([^)]+)\)")
SCHEME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*:")


def _read_lines(path: Path) -> list[str] | None:
    try:
        return path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return None


def _strip_code_blocks(lines: list[str]) -> list[tuple[int, str]]:
    """Return (1-based lineno, line) tuples excluding fenced code blocks."""
    out: list[tuple[int, str]] = []
    fence: str | None = None
    for lineno, line in enumerate(lines, start=1):
        match = FENCE_RE.match(line)
        if match:
            marker = match.group(1)[0]
            if fence is None:
                fence = marker
            elif marker == fence:
                fence = None
            continue
        if fence is None:
            out.append((lineno, line))
    return out


def _heading_slug(raw: str) -> str:
    text = re.sub(r"`([^`]*)`", r"\1", raw)
    text = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", text)
    text = text.strip().lower()
    text = re.sub(r"[^\w\s-]", "", text, flags=re.UNICODE)
    text = re.sub(r"\s", "-", text)
    return text


def _collect_anchors(path: Path) -> set[str]:
    lines = _read_lines(path)
    if lines is None:
        return set()
    anchors: set[str] = set()
    counts: dict[str, int] = {}
    for _lineno, line in _strip_code_blocks(lines):
        m = HEADING_RE.match(line)
        if not m:
            continue
        base = _heading_slug(m.group(2))
        if not base:
            continue
        n = counts.get(base, 0)
        counts[base] = n + 1
        anchors.add(base if n == 0 else f"{base}-{n}")
    return anchors


def _result(name: str, passed: bool, findings: list[str], details: dict[str, Any] | None = None) -> dict[str, Any]:
    item: dict[str, Any] = {"name": name, "passed": passed, "findings": findings}
    if details is not None:
        item["details"] = details
    return item


def check_links_and_anchors(doc_paths: list[Path], repo_root: Path) -> dict[str, Any]:
    findings: list[str] = []
    links_checked = 0
    anchor_cache: dict[Path, set[str]] = {}

    for doc in doc_paths:
        lines = _read_lines(doc)
        if lines is None:
            findings.append(f"{doc}: missing or unreadable")
            continue
        try:
            label = str(doc.relative_to(repo_root))
        except ValueError:
            label = str(doc)

        for lineno, line in _strip_code_blocks(lines):
            cleaned = INLINE_CODE_RE.sub("", line)
            for match in MD_LINK_RE.finditer(cleaned):
                raw_target = match.group(1).strip()
                if raw_target.startswith("<") and ">" in raw_target:
                    target = raw_target[1 : raw_target.index(">")].strip()
                else:
                    target = raw_target.split(None, 1)[0]
                if not target or SCHEME_RE.match(target) or target.startswith("//"):
                    continue

                links_checked += 1
                path_part, _, frag_part = target.partition("#")
                path_part = unquote(path_part)
                frag_part = unquote(frag_part)

                resolved = doc if not path_part else (doc.parent / path_part).resolve()
                if not resolved.exists():
                    findings.append(f"{label}:{lineno}: broken link target '{target}' -> {resolved}")
                    continue

                if frag_part and resolved.is_file() and resolved.suffix.lower() in {".md", ".markdown"}:
                    if resolved not in anchor_cache:
                        anchor_cache[resolved] = _collect_anchors(resolved)
                    if frag_part.lower() not in anchor_cache[resolved]:
                        findings.append(f"{label}:{lineno}: missing anchor '#{frag_part}' in '{resolved.name}'")

    return _result("relative_links_and_anchors", not findings, findings, {"links_checked": links_checked})


def check_stale_terms(doc_paths: list[Path], repo_root: Path) -> dict[str, Any]:
    findings: list[str] = []
    for doc in doc_paths:
        lines = _read_lines(doc)
        if lines is None:
            findings.append(f"{doc}: missing or unreadable")
            continue
        try:
            label = str(doc.relative_to(repo_root))
        except ValueError:
            label = str(doc)

        for lineno, line in enumerate(lines, start=1):
            hits = list(dict.fromkeys(m.group(0) for m in STALE_TERMS_RE.finditer(line)))
            if hits:
                findings.append(f"{label}:{lineno}: stale term(s) {', '.join(hits)} | {line.strip()}")

    return _result("stale_terms", not findings, findings)


def check_em_dashes(doc_paths: list[Path], repo_root: Path) -> dict[str, Any]:
    findings: list[str] = []
    for doc in doc_paths:
        lines = _read_lines(doc)
        if lines is None:
            findings.append(f"{doc}: missing or unreadable")
            continue
        try:
            label = str(doc.relative_to(repo_root))
        except ValueError:
            label = str(doc)

        for lineno, line in enumerate(lines, start=1):
            if EM_DASH in line:
                findings.append(f"{label}:{lineno}: forbidden em dash (U+2014) | {line.strip()}")

    return _result("em_dashes", not findings, findings)


def _python_words(repo_root: Path, folders: tuple[str, ...]) -> set[str]:
    words: set[str] = set()
    for folder in folders:
        for path in sorted((repo_root / folder).rglob("*.py")):
            words.update(re.findall(r"\w+", "\n".join(_read_lines(path) or [])))
    return words


def check_code_names(doc_paths: list[Path], repo_root: Path) -> dict[str, Any]:
    """A type or a test that a page names in code font must still be a word in the code."""
    types = _python_words(repo_root, ("src", "prompt_checks"))
    tests = _python_words(repo_root, ("tests",))
    findings: list[str] = []
    for doc in doc_paths:
        lines = _read_lines(doc)
        if lines is None:
            findings.append(f"{doc}: missing or unreadable")
            continue
        try:
            label = str(doc.relative_to(repo_root))
        except ValueError:
            label = str(doc)

        for lineno, line in _strip_code_blocks(lines):
            gone = [name for name in TYPE_NAME_RE.findall(line) if name not in types]
            gone += [name for name in TEST_NAME_RE.findall(line) if name not in tests]
            for name in dict.fromkeys(gone):
                findings.append(f"{label}:{lineno}: `{name}` is not in the code")

    return _result("code_names", not findings, findings)


def format_report(report: dict[str, Any]) -> str:
    lines: list[str] = []
    for chk in report["checks"]:
        status = "PASS" if chk["passed"] else "FAIL"
        lines.append(f"[{status}] {chk['name']}")
        for finding in chk["findings"]:
            lines.append(f"  - {finding}")
    passed = sum(1 for c in report["checks"] if c["passed"])
    total = len(report["checks"])
    overall = "PASS" if report["ok"] else "FAIL"
    lines.append(f"Summary: {overall} ({passed}/{total} checks passed)")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Verify doc links, anchors, stale terms, em dashes and code names."
    )
    parser.add_argument("--repo-root", default=".", help="Repository root path (default: '.').")
    parser.add_argument(
        "--docs",
        nargs="+",
        help="Optional doc paths to check instead of the default set.",
    )
    parser.add_argument("--json", action="store_true", help="Emit JSON output instead of text.")
    args = parser.parse_args(argv)

    repo_root = Path(args.repo_root).resolve()
    raw_docs = args.docs if args.docs else list(DEFAULT_DOCS)
    doc_paths = [Path(p).resolve() if Path(p).is_absolute() else (repo_root / p).resolve() for p in raw_docs]

    checks = [
        check_links_and_anchors(doc_paths, repo_root),
        check_stale_terms(doc_paths, repo_root),
        check_em_dashes(doc_paths, repo_root),
        # With --docs, the named pages are checked. Otherwise only the pages that promise real names.
        check_code_names(doc_paths if args.docs else [repo_root / doc for doc in CODE_NAME_DOCS], repo_root),
    ]

    report = {
        "repo_root": str(repo_root),
        "docs": [str(p) for p in doc_paths],
        "ok": all(c["passed"] for c in checks),
        "checks": checks,
    }
    if args.json:
        print(json.dumps(report, indent=2))
    else:
        print(format_report(report))
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
