#!/usr/bin/env python3
"""Verify links, em dashes and code names in every page of the repository."""

from __future__ import annotations

import argparse
import builtins
import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Any
from urllib.parse import unquote

EM_DASH = "\u2014"

# Every tracked page is checked, so a new page needs no list. Old prompt versions keep the names of their time.
NOT_PAGES = "src/orchestrator/prompts/"
# Skill pages also name the shell variables and scratch files of their own examples.
SKILL_FOLDERS = (".agents/", ".claude/")

# These two pages promise real names only. Other pages also name parts of Docker, libraries and plans.
CONTRACT_PAGES = ("docs/contracts.md", "docs/change-a-contract.md")

# Words that can only be a name from the code: `BrowserRecord`, `problem_seen`, `_code`, `BF_COPIES`.
CODE_NAME_RE = re.compile(r"(?<![\w/.-])(?:[A-Z][a-z0-9]+(?:[A-Z][a-z0-9]*)+|_*[A-Za-z][A-Za-z0-9]*_\w+|_+[A-Za-z]\w*)\b")
# A whole code span that is one word, such as `passed`, and not a value such as `30s`. Read in the contract pages only,
# because elsewhere `Image` can be a word of Docker's.
WORD_SPAN_RE = re.compile(r"`([A-Za-z]\w*)`")
URL_RE = re.compile(r"https?://\S+")
NOT_CODE_NAMES = frozenset({"KiB", "MiB", "GiB", "__builtins__"})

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


def _strip_code_blocks(lines: list[str], keep_diagrams: bool = False) -> list[tuple[int, str]]:
    """Return (1-based lineno, line) tuples excluding fenced code blocks, or all but the Mermaid ones."""
    out: list[tuple[int, str]] = []
    fence: str | None = None
    diagram = False
    for lineno, line in enumerate(lines, start=1):
        match = FENCE_RE.match(line)
        if match:
            marker = match.group(1)[0]
            if fence is None:
                fence = marker
                diagram = keep_diagrams and line.strip().endswith("mermaid")
            elif marker == fence:
                fence = None
            continue
        if fence is None or diagram:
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


def _tracked_files(repo_root: Path) -> list[str]:
    done = subprocess.run(["git", "-C", str(repo_root), "ls-files", "-z"], capture_output=True, text=True, check=True)
    return [name for name in done.stdout.split("\0") if name and (repo_root / name).is_file()]


def tracked_pages(repo_root: Path) -> list[Path]:
    """Every Markdown page in the repository, except the prompts."""
    return [repo_root / f for f in _tracked_files(repo_root) if f.endswith(".md") and not f.startswith(NOT_PAGES)]


def _is_code(name: str) -> bool:
    # This file and its test name things that are gone.
    return not name.endswith((".md", ".lock", "check_docs.py", "test_docs_check.py"))


def _words_that_left_the_code(repo_root: Path) -> set[str]:
    """Every word in a line that a commit removed from the code. Git keeps this list, so nobody has to."""
    log = ["git", "-C", str(repo_root), "log", "--no-merges", "--no-ext-diff", "--no-color", "--no-renames",
           "--unified=0", "--format=", "-p", "HEAD"]
    done = subprocess.run(log, capture_output=True, text=True, errors="replace", check=True)
    words: set[str] = set()
    counts = False
    for line in done.stdout.splitlines():
        if line.startswith("diff --git "):
            counts = _is_code(line)
        elif counts and line.startswith("-"):
            words.update(re.findall(r"\w+", line))
    return words


def _is_shallow(repo_root: Path) -> bool:
    command = ["git", "-C", str(repo_root), "rev-parse", "--is-shallow-repository"]
    return subprocess.run(command, capture_output=True, text=True, check=True).stdout.strip() == "true"


def _code_words(repo_root: Path) -> set[str]:
    """Every word in a tracked file that is not a page, and in the paths of those files."""
    words: set[str] = set()
    for name in _tracked_files(repo_root):
        if not _is_code(name):
            continue
        words.update(re.findall(r"\w+", name))
        try:
            words.update(re.findall(r"\w+", (repo_root / name).read_text(encoding="utf-8")))
        except UnicodeDecodeError:
            continue
    return words


def check_code_names(doc_paths: list[Path], repo_root: Path) -> dict[str, Any]:
    """No page may use a name that left the code, in a sentence or a diagram. A contract page may use only real names."""
    if _is_shallow(repo_root):
        return _result("code_names", False, ["this clone has no history to compare with. Run: git fetch --unshallow"])
    known = _code_words(repo_root) | NOT_CODE_NAMES | set(dir(builtins))
    gone = _words_that_left_the_code(repo_root)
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
        if label.startswith(SKILL_FOLDERS):
            continue

        for lineno, line in _strip_code_blocks(lines, keep_diagrams=True):
            text = URL_RE.sub("", line)
            strict = label in CONTRACT_PAGES
            for name in dict.fromkeys(CODE_NAME_RE.findall(text) + (WORD_SPAN_RE.findall(text) if strict else [])):
                if name not in known and (strict or name in gone):
                    findings.append(f"{label}:{lineno}: `{name}` is not in the code. Use the name that replaced it")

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
        description="Verify doc links, anchors, em dashes and code names."
    )
    parser.add_argument("--repo-root", default=".", help="Repository root path (default: '.').")
    parser.add_argument(
        "--docs",
        nargs="+",
        help="Optional doc paths to check instead of every tracked page.",
    )
    parser.add_argument("--json", action="store_true", help="Emit JSON output instead of text.")
    args = parser.parse_args(argv)

    repo_root = Path(args.repo_root).resolve()
    doc_paths = [(repo_root / p).resolve() for p in args.docs] if args.docs else tracked_pages(repo_root)

    checks = [
        check_links_and_anchors(doc_paths, repo_root),
        check_em_dashes(doc_paths, repo_root),
        check_code_names(doc_paths, repo_root),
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
