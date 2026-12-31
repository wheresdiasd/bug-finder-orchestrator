#!/usr/bin/env python3
"""Find sensitive changes in a git diff and keep one review section in a PR body."""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path
from typing import NamedTuple

START = "<!-- pr-human-review:start -->"
END = "<!-- pr-human-review:end -->"
MAX_LINES_PER_FINDING = 5

SECRET = re.compile(
    r"-----BEGIN [A-Z ]*PRIVATE KEY-----|\bAKIA[0-9A-Z]{16}\b|\bgh[pousr]_[A-Za-z0-9]{30,}"
    r"|\bsk-[A-Za-z0-9_-]{20,}"
    r"|\b[A-Z0-9_]*(?:KEY|SECRET|TOKEN|PASSWORD)\s*[:=]\s*[A-Za-z0-9_+/-]{12,}"
    r"|(?i:(?:api_?key|secret|password|token)[\"']?\s*[:=]\s*[\"'][^\"'\s]{12,}[\"'])"
)


class Rule(NamedTuple):
    """A sensitive area, matched by file path or by changed line."""

    area: str
    why: str
    path: str | None = None
    line: str | None = None
    signs: str = "+-"
    where: str = "code"  # files the line pattern applies to: code, tests, or any


# Only risks that the code's design cannot prevent. Before adding a rule, try to make the mistake impossible.
RULES = [
    Rule("Possible secret", "A credential in git history stays exposed.", line=SECRET.pattern, signs="+", where="any"),
    Rule("Environment file", "It may hold credentials or choose the models.", path=r"(^|/)[^/]*\.(env|dev\.vars)(\.|$)"),
    Rule("Sandbox isolation", "AI-written code runs here, so a mistake can expose the host.",
         path=r"^src/sandbox/|^docker/|(^|/)(Dockerfile[^/]*|\.dockerignore|(docker-)?compose[^/]*\.ya?ml)$|^bf$"),
    Rule("Gates and permissions", "This decides which runs continue and what the model can touch.",
         path=r"(^|/)(gates|repo_agent|page_steps)\.py$"),
    Rule("Safety checks", "This can weaken the checks applied to later changes.",
         path=r"^\.github/|^check$|(^|/)CODEOWNERS$|^\.claude/|^\.agents/|^prompt_checks/"
              r"|(^|/)(conftest|test_protections|test_container_safety)\.py$"),
    Rule("Safety checks", "This can weaken the checks applied to later changes.",
         line=r"pytest\.(mark\.)?(skip|xfail|importorskip)", signs="+", where="tests"),
    Rule("Rule exception", "This lets a line break a rule. Did that person approve it?",
         line=r"allowed: .*; approved by ", signs="+", where="any"),
    Rule("Model or prompt", "Unit tests do not show whether the model's answers got worse.",
         path=r"(^|/)prompts/|(^|/)(models|prompt_registry|\w*_prompts)\.py$"),
    Rule("Dependencies", "New packages run with the project's access.",
         path=r"(^|/)(pyproject\.toml|requirements[^/]*\.txt|package\.json|uv\.lock|package-lock\.json)$"),
]


class Change(NamedTuple):
    """One added or removed line."""

    sign: str
    number: int
    text: str


def git(*args: str) -> str:
    """Run git and return its output, raising on failure."""
    done = subprocess.run(["git", *args], capture_output=True, check=False)
    if done.returncode:
        raise RuntimeError(done.stderr.decode("utf-8", "replace").strip() or f"git {args[0]} failed")
    return done.stdout.decode("utf-8", "replace")


def kind_of(path: str) -> str:
    """Return tests, docs or code, so rules skip files they do not fit."""
    if re.search(r"(^|/)(tests?|__tests__)/|(^|/)test_[^/]+$|\.(test|spec)\.\w+$", path):
        return "tests"
    if path.endswith((".md", ".rst", ".txt")) or path.startswith("docs/"):
        return "docs"
    return "code"


def parse_hunks(diff: str) -> list[Change]:
    """Read changed lines with their numbers from a single-file, zero-context diff."""
    changes: list[Change] = []
    old = new = 0
    in_hunk = False
    for raw in diff.split("\n"):
        header = re.match(r"@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@", raw)
        if header:
            old, new, in_hunk = int(header[1]), int(header[2]), True
        elif in_hunk and raw.startswith("+"):
            changes.append(Change("+", new, raw[1:]))
            new += 1
        elif in_hunk and raw.startswith("-"):
            changes.append(Change("-", old, raw[1:]))
            old += 1
    return changes


def shown(change: Change) -> dict[str, object]:
    """Describe a changed line without printing a secret."""
    text = "[hidden: possible secret]" if SECRET.search(change.text) else change.text.strip()[:160]
    return {"side": "added" if change.sign == "+" else "removed", "line": change.number, "text": text}


def find_in_file(path: str, status: str, changes: list[Change], binary: bool = False) -> list[dict[str, object]]:
    """Apply every rule to one changed file."""
    kind = kind_of(path)
    findings: dict[str, dict[str, object]] = {}
    for rule in RULES:
        path_hit = bool(rule.path and re.search(rule.path, path))
        line_hits = []
        if rule.line and rule.where in ("any", kind):
            line_hits = [c for c in changes if c.sign in rule.signs and re.search(rule.line, c.text)]
        if not (path_hit or line_hits):
            continue
        entry = findings.setdefault(rule.area, {
            "area": rule.area, "file": path, "file_status": status, "why": rule.why,
            "added": sum(c.sign == "+" for c in changes), "removed": sum(c.sign == "-" for c in changes),
            "matched_lines": 0, "lines": [],
        })
        entry["matched_lines"] += len(line_hits)  # type: ignore[operator]
        entry["lines"] = (entry["lines"] + [shown(c) for c in line_hits])[:MAX_LINES_PER_FINDING]  # type: ignore[operator]
    if binary:
        findings["Unreadable file"] = {
            "area": "Unreadable file", "file": path, "file_status": status,
            "why": "The scanner cannot read binary content.",
            "added": 0, "removed": 0, "matched_lines": 0, "lines": [],
        }
    return list(findings.values())


def scan(base: str, head: str) -> dict[str, object]:
    """Scan what head changed since it left base."""
    head_sha = git("rev-parse", "--verify", f"{head}^{{commit}}").strip()
    base_sha = git("merge-base", base, head_sha).strip()
    # Renames count as delete plus add, so moving a sensitive file cannot hide it.
    names = git("diff", "--no-renames", "--name-status", "-z", base_sha, head_sha).split("\0")[:-1]
    findings: list[dict[str, object]] = []
    for status, path in zip(names[::2], names[1::2]):
        diff = git("diff", "--no-renames", "--no-ext-diff", "--no-textconv", "--no-color", "--unified=0", "--inter-hunk-context=0",
                   base_sha, head_sha, "--", f":(top,literal){path}")
        changes = parse_hunks(diff)
        binary = not changes and "\nBinary files " in diff
        findings += find_in_file(path, status, changes, binary)
    order = {area: i for i, area in enumerate(dict.fromkeys(r.area for r in RULES))}
    findings.sort(key=lambda f: (order.get(str(f["area"]), len(order)), str(f["file"])))
    return {"base": base_sha, "head": head_sha, "files_changed": len(names) // 2, "findings": findings}


def upsert(body: str, section: str) -> str:
    """Replace the review section in a PR body, or append it when missing."""
    if START in section or END in section:
        raise ValueError("The section must not contain the marker comments.")
    if (body.count(START), body.count(END)) not in {(0, 0), (1, 1)}:
        raise ValueError("The PR body has broken or repeated review markers. Fix them by hand.")
    block = f"{START}\n{section.strip()}\n{END}"
    if START not in body:
        return f"{body.rstrip()}\n\n{block}\n".lstrip()
    start, end = body.index(START), body.index(END)
    if end < start:
        raise ValueError("The review markers are in the wrong order. Fix them by hand.")
    return body[:start] + block + body[end + len(END):]


def check(event: dict[str, dict]) -> tuple[str, bool]:
    """Scan a GitHub pull request and report whether its body covers every flagged file."""
    pull = event["pull_request"]
    result = scan(pull["base"]["sha"], pull["head"]["sha"])
    findings = result["findings"]
    body = pull["body"] or ""
    section = body[body.index(START):body.index(END)] if START in body and END in body else ""
    files = {str(f["file"]) for f in findings}  # type: ignore[union-attr, index]
    missing = sorted(f for f in files if f"`{f}`" not in section and f"`{f}:" not in section)

    def safe(value: object) -> str:
        return re.sub(r"[`|\r\n]", " ", str(value))

    report = ["## Human review scan", "", f"{len(findings)} findings in {len(files)} of {result['files_changed']} changed files.", ""]
    if findings:
        report += ["| Area | File | Why |", "| --- | --- | --- |"]
        report += [f"| {f['area']} | `{safe(f['file'])}` | {f['why']} |" for f in findings]
    if missing:
        report += ["", "**The PR description does not cover these files:**", *(f"- `{safe(f)}`" for f in missing),
                   "", "Run the `pr-human-review` skill and update the PR description."]
    return "\n".join(report) + "\n", not missing


def main() -> int:
    """Run the scan, upsert or check command."""
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    scan_args = commands.add_parser("scan", help="print sensitive changes as JSON")
    scan_args.add_argument("--base", default="origin/main")
    scan_args.add_argument("--head", default="HEAD")
    upsert_args = commands.add_parser("upsert", help="write the section into a PR body file")
    upsert_args.add_argument("--body", type=Path, required=True)
    upsert_args.add_argument("--section", type=Path, required=True)
    check_args = commands.add_parser("check", help="fail if a PR body leaves out a flagged file")
    check_args.add_argument("--event", type=Path, required=True, help="GitHub pull_request event file")
    args = parser.parse_args()
    try:
        if args.command == "scan":
            print(json.dumps(scan(args.base, args.head), indent=2))
        elif args.command == "check":
            report, passed = check(json.loads(args.event.read_text(encoding="utf-8")))
            print(report)
            return 0 if passed else 1
        else:
            body = args.body.read_text(encoding="utf-8")
            args.body.write_text(upsert(body, args.section.read_text(encoding="utf-8")), encoding="utf-8")
    except (RuntimeError, ValueError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
