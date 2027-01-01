#!/usr/bin/env python3
"""Drive the real containerized bug finder.

Subcommands:
  doctor  Check Docker, user ID, resources, and (with --paid) credentials + website repo.
  run     Free end-to-end verification using fixtures/mini-site/ and scripted_ai.py.
  paid    Opt-in live AI verification (--mode micro or --mode full) using real credentials.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import signal
import statistics
import subprocess
import tempfile
import time
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[4]
SKILL_DIR = Path(__file__).resolve().parents[1]
MINI_SITE_FIXTURE = SKILL_DIR / "fixtures/mini-site"
SCRIPTED_AI = SKILL_DIR / "scripts/scripted_ai.py"

PAID_BROKEN_BRANCH = "test/waitlist-header-click"
PAID_BUG_REPORT = "I clicked Join the waitlist and nothing happened."
PAID_EXPECTED_FILE = "src/JourneyNavigation.tsx"

MINI_BUG_REPORT = "I clicked Join the waitlist and nothing happened."
MINI_EXPECTED_FILE = "app.js"
MINI_EXPECTED_FAILED_STEP = "join-dialog"
NON_BUG_REPORT = "Hello, what is the weather today?"
# Every copy gets its own customer folder, so a verify run never reads or writes ~/.config/bug-finder-customer.
VERIFY_CUSTOMER = "verify-customer"

IDENTITY_FILES = (
    "credential-config.json",
    "certificate-config.json",
    "certificate.pem",
    "private-key.pem",
)
FIXTURE_REQUIRED_FILES = (
    "package.json",
    "package-lock.json",
    "scripts/dev-local.mjs",
    "index.html",
    "app.js",
    "feature_map.md",
)

# USD per 1M tokens (input, cached_read, cache_write, output), checked 2026-12-28 from official Anthropic and Google pricing pages.
PRICES: dict[str, tuple[float, float, float, float]] = {
    "claude-haiku-5-5": (0.10, 0.01, 0.125, 0.50),
    "claude-sonnet-5-6": (2.00, 0.10, 2.50, 10.00),
    "gemini-3.5-flash-lite": (0.30, 0.03, 0.30, 2.50),
}

CheckFn = Callable[[str, bool, object], None]


class _TerminatedBySignal(BaseException):
    """Raised by SIGTERM/SIGHUP handlers to unwind cleanly through finally cleanup."""

    def __init__(self, signum: int) -> None:
        self.signum = signum
        try:
            name = signal.Signals(signum).name
        except ValueError:
            name = str(signum)
        super().__init__(f"terminated by {name} ({signum})")


def identity_dir(env: Mapping[str, str] | None = None) -> Path:
    """Return the identity directory from BF_IDENTITY_DIR or ~/.config/bug-finder-identity."""
    source = os.environ if env is None else env
    raw = source.get("BF_IDENTITY_DIR")
    if raw:
        return Path(raw).expanduser()
    return Path.home() / ".config/bug-finder-identity"


def find_site_repo(
    given: str | None = None,
    *,
    root: Path = ROOT,
    env: Mapping[str, str] | None = None,
) -> Path:
    """Discover the website repo via --site-repo, BF_SITE_REPO, local targets, or git common dir."""
    source = os.environ if env is None else env
    candidates: list[Path] = []
    if given:
        candidates.append(Path(given).expanduser())
    if source.get("BF_SITE_REPO"):
        candidates.append(Path(source["BF_SITE_REPO"]).expanduser())
    candidates.append(root / "targets/oneup-landing")
    common = subprocess.run(
        ["git", "-C", str(root), "rev-parse", "--path-format=absolute", "--git-common-dir"],
        capture_output=True,
        text=True,
    )
    if common.returncode == 0 and common.stdout.strip():
        candidates.append(Path(common.stdout.strip()).parent / "targets/oneup-landing")
    return next((path for path in candidates if path.is_dir()), candidates[0])


def normalize_model_id(model: str) -> str:
    """Strip optional provider: or models/ prefix from a recorded model identifier."""
    bare = model.split(":", 1)[1] if ":" in model else model
    if bare.startswith("models/"):
        bare = bare.removeprefix("models/")
    return bare


def cost(usage: Mapping[str, Any]) -> float:
    """Compute USD cost from LangChain UsageMetadata per model.

    Handles bare model IDs, optional provider: prefixes, and missing
    input_token_details/cache_creation/output_token_details fields.
    """
    total = 0.0
    for model, used in usage.items():
        bare = normalize_model_id(model)
        price = next((rates for name, rates in PRICES.items() if bare.startswith(name)), None)
        if price is None:
            raise KeyError(f"Unknown model for cost calculation: {model!r}")
        fresh, read, write, out = price
        details = used.get("input_token_details") or {}
        cached = int(details.get("cache_read") or 0)
        written = sum(
            int(amount or 0)
            for key, amount in details.items()
            if key == "cache_creation" or key.startswith("ephemeral")
        )
        input_tokens = int(used.get("input_tokens") or 0)
        output_tokens = int(used.get("output_tokens") or 0)
        fresh_tokens = max(0, input_tokens - cached - written)
        total += fresh_tokens * fresh + cached * read + written * write + output_tokens * out
    return total / 1e6


def format_usage_lines(usage: Mapping[str, Any]) -> list[str]:
    """Format exact per-model token counts for console output."""
    lines: list[str] = []
    for model, used in sorted(usage.items()):
        details = used.get("input_token_details") or {}
        cached = int(details.get("cache_read") or 0)
        written = sum(
            int(amount or 0)
            for key, amount in details.items()
            if key == "cache_creation" or key.startswith("ephemeral")
        )
        inp = int(used.get("input_tokens") or 0)
        out = int(used.get("output_tokens") or 0)
        lines.append(
            f"      {model}: input={inp} (cache_read={cached}, cache_write={written}) output={out}"
        )
    return lines


def extract_usage_from_log(log_path: Path) -> dict[str, Any] | None:
    """Return the latest recorded usage payload from one JSONL event log."""
    if not log_path.is_file():
        return None
    usage: dict[str, Any] | None = None
    for line in log_path.read_text(encoding="utf-8", errors="replace").splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if isinstance(event, dict) and event.get("event") == "usage":
            payload = event.get("payload")
            if isinstance(payload, dict) and isinstance(payload.get("models"), dict):
                usage = payload["models"]
    return usage


def extract_usage_from_logs(logs_dir: Path) -> dict[str, Any] | None:
    """Return the latest usage payload across all *.log files in logs_dir."""
    if not logs_dir.is_dir():
        return None
    for log_path in sorted(logs_dir.glob("*.log"), key=lambda p: p.stat().st_mtime, reverse=True):
        usage = extract_usage_from_log(log_path)
        if usage:
            return usage
    return None


def parse_log_path_from_stderr(stderr: str) -> Path | None:
    """Extract the `Log: <path>` path printed by ./bf run."""
    matches = re.findall(r"^Log:\s*(.+)$", stderr, flags=re.MULTILINE)
    if not matches:
        return None
    return Path(matches[-1].strip())


def count_records(folder: Path) -> int:
    """Count files stored under <folder>/var/records (0 on a baseline repo without persistence)."""
    records_dir = folder / "var/records"
    if not records_dir.is_dir():
        return 0
    return sum(1 for item in records_dir.rglob("*") if item.is_file())


def record_names(folder: Path) -> set[str]:
    """Return the names of the saved records under <folder>/var/records."""
    records_dir = folder / "var/records"
    return {item.name for item in records_dir.glob("*.json")} if records_dir.is_dir() else set()


def new_record(folder: Path, before: set[str]) -> tuple[dict[str, Any] | None, str | None]:
    """Return the one record saved since `before`, or why there is not exactly one."""
    added = sorted(record_names(folder) - before)
    if len(added) != 1:
        return None, f"expected one new record in var/records, found {added}"
    try:
        parsed = json.loads((folder / "var/records" / added[0]).read_text(encoding="utf-8"))
    except ValueError as exc:
        return None, f"invalid record JSON: {exc}"
    if not isinstance(parsed, dict):
        return None, f"expected a JSON object, got {type(parsed).__name__}"
    return parsed, None


def evaluate_record(
    record: dict[str, Any],
    *,
    ending: str,
    steps: range,
    has_files: bool,
    run_id: str | None = None,
) -> list[tuple[str, bool, object]]:
    """Check one saved record: its version, customer, ending, numbered steps, token names and evidence files."""
    finished = record.get("finished") or {}
    kind = (finished.get("ending") or {}).get("kind")
    saved_steps = finished.get("steps") or []
    tokens = finished.get("tokens") or {}
    files = record.get("files") or []
    checks: list[tuple[str, bool, object]] = [
        ("record has record_version 1", record.get("record_version") == 1, record.get("record_version")),
        ("record names the verify customer", (record.get("place") or {}).get("customer") == VERIFY_CUSTOMER, record.get("place")),
        (f"record ending is {ending}", kind == ending, kind or finished),
        (f"record has {steps.start}-{steps.stop - 1} steps", len(saved_steps) in steps, len(saved_steps)),
        (
            "record steps are numbered from 1",
            [step.get("sequence") for step in saved_steps] == list(range(1, len(saved_steps) + 1)),
            [step.get("sequence") for step in saved_steps],
        ),
        ("record names each model with its provider", bool(tokens) and all(":" in name for name in tokens), sorted(tokens)),
        (
            "record lists evidence files" if has_files else "record lists no evidence files",
            bool(files) == has_files,
            [item.get("path") for item in files],
        ),
    ]
    if run_id is not None:
        checks.append(("record run_id matches the answer", record.get("run_id") == run_id, record.get("run_id")))
    return checks


def summarize_timings(
    iterations: list[dict[str, float]],
    *,
    build_seconds: float,
    start_seconds: float,
) -> dict[str, Any]:
    """Summarize repeat timings: median, min, max, spread, and observed limiter."""
    totals = [row["total_seconds"] for row in iterations]
    bug_times = [row["bug_seconds"] for row in iterations]
    non_bug_times = [row["non_bug_seconds"] for row in iterations]

    if not totals:
        return {
            "build_seconds": round(build_seconds, 2),
            "start_seconds": round(start_seconds, 2),
            "iterations": [],
            "median_seconds": 0.0,
            "min_seconds": 0.0,
            "max_seconds": 0.0,
            "spread_seconds": 0.0,
            "observed_limiter": "none",
        }

    med_total = statistics.median(totals)
    min_total = min(totals)
    max_total = max(totals)
    spread = max_total - min_total
    med_bug = statistics.median(bug_times)
    med_non_bug = statistics.median(non_bug_times)

    if med_bug >= med_non_bug * 2 and med_bug >= 9.0:
        limiter = "playwright_assertion_timeout_10s"
    elif med_bug >= med_non_bug:
        limiter = "sandbox_bug_repro"
    else:
        limiter = "stage1_container_startup"

    return {
        "build_seconds": round(build_seconds, 2),
        "start_seconds": round(start_seconds, 2),
        "iterations": [
            {k: round(v, 2) for k, v in row.items()}
            for row in iterations
        ],
        "median_seconds": round(med_total, 2),
        "min_seconds": round(min_total, 2),
        "max_seconds": round(max_total, 2),
        "spread_seconds": round(spread, 2),
        "median_bug_seconds": round(med_bug, 2),
        "median_non_bug_seconds": round(med_non_bug, 2),
        "observed_limiter": limiter,
    }


def _failed_step_matches(tried: Any, expected_step: str) -> bool:
    """Return True when stage2.tried records a FAILED at step naming expected_step."""
    if not isinstance(tried, list):
        return False
    return any(
        isinstance(entry, str) and "FAILED at" in entry and expected_step in entry
        for entry in tried
    )


def evaluate_bug_answer(
    payload: dict[str, Any],
    *,
    expected_file: str,
    expected_failed_step: str | None = None,
) -> list[tuple[str, bool, object]]:
    """Validate JSON output from a planted-bug run against origin/main's Stage 2 schema."""
    stage1 = payload.get("stage1") if isinstance(payload.get("stage1"), dict) else {}
    stage2 = payload.get("stage2") if isinstance(payload.get("stage2"), dict) else {}
    suspected = [str(item).lstrip("/") for item in (stage2.get("suspected_files") or [])]
    tried = stage2.get("tried")
    problem_seen = stage2.get("problem_seen") is True
    step_ok = expected_failed_step is None or _failed_step_matches(tried, expected_failed_step)
    if not problem_seen:
        problem_detail: object = stage2.get("stop_reason") or stage2
    elif not step_ok:
        problem_detail = f"expected failed step mentioning {expected_failed_step!r}, got tried={tried!r}"
    else:
        problem_detail = None
    return [
        ("Stage 1 proceeded to Stage 2", stage1.get("proceed_to_stage2") is True, stage1),
        ("Stage 2 saw the planted bug (problem_seen: true)", problem_seen and step_ok, problem_detail),
        ("Stage 2 finished with no stop_reason", stage2.get("stop_reason") is None, stage2.get("stop_reason")),
        (f"Stage 2 named {expected_file} in suspected_files", expected_file in suspected, suspected),
    ]


def check_negative_control(
    rows: list[dict[str, Any]],
    *,
    repeat: int,
    expected_file: str = MINI_EXPECTED_FILE,
) -> tuple[bool, str]:
    """Verify --break-plan failed ONLY on the exact 3 planted-bug checks per iteration."""
    expected_failures: dict[str, object] = {}
    for idx in range(1, repeat + 1):
        prefix = f"[iter {idx}/{repeat}] " if repeat > 1 else ""
        expected_failures[f"{prefix}Stage 2 saw the planted bug (problem_seen: true)"] = "problem_not_seen"
        expected_failures[f"{prefix}Stage 2 finished with no stop_reason"] = "problem_not_seen"
        expected_failures[f"{prefix}Stage 2 named {expected_file} in suspected_files"] = []

    failed_rows = [row for row in rows if not row["passed"]]
    if not failed_rows:
        return False, "UNEXPECTED PASS"

    cleanup_passed = any(
        row["check"] == "nothing is left after the clean-up" and row["passed"]
        for row in rows
    )
    if not cleanup_passed or len(failed_rows) != len(expected_failures):
        return False, "UNEXPECTED FAILURE"

    for row in failed_rows:
        name = row["check"]
        if name not in expected_failures or row.get("detail") != expected_failures[name]:
            return False, "UNEXPECTED FAILURE"

    if {row["check"] for row in failed_rows} != set(expected_failures):
        return False, "UNEXPECTED FAILURE"

    return True, "NEGATIVE CONTROL VERIFIED (planted bug missed as expected)"


def evaluate_non_bug_answer(payload: dict[str, Any]) -> list[tuple[str, bool, object]]:
    """Validate JSON output from a non-bug report that must stop at Stage 1."""
    return [
        ("non-bug run stopped at Stage 1 without stage2", "stage2" not in payload, sorted(payload.keys())),
        ("non-bug run set proceed_to_stage2: false", payload.get("proceed_to_stage2") is False, payload.get("proceed_to_stage2")),
        ("non-bug run set status: not_a_bug", payload.get("status") == "not_a_bug", payload.get("status")),
    ]


def docker(*args: str) -> str:
    return subprocess.run(["docker", *args], capture_output=True, text=True, check=True).stdout.strip()


def make_fixture_repo(fixture_dir: Path, dest: Path) -> Path:
    """Create a temporary git repository on branch main from fixtures/mini-site/."""
    shutil.copytree(fixture_dir, dest)
    subprocess.run(["git", "-C", str(dest), "init", "-b", "main"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(dest), "config", "user.email", "verify@local"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(dest), "config", "user.name", "verify"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(dest), "add", "."], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(dest), "commit", "-m", "mini-site fixture"], check=True, capture_output=True)
    return dest


def available_memory_kb() -> int | None:
    """Return MemAvailable from /proc/meminfo in KiB, or None if unavailable."""
    meminfo = Path("/proc/meminfo")
    if not meminfo.is_file():
        return None
    for line in meminfo.read_text(encoding="utf-8").splitlines():
        if line.startswith("MemAvailable:"):
            return int(line.split()[1])
    return None


def doctor(
    site_repo: Path,
    *,
    paid: bool = False,
    require_site_repo: bool | None = None,
    root: Path = ROOT,
    env: Mapping[str, str] | None = None,
) -> list[str]:
    """Check prerequisites without mutating state. Returns a list of problems."""
    problems: list[str] = []
    if subprocess.run(["docker", "info"], capture_output=True).returncode != 0:
        return ["Docker is not available."]
    if os.getuid() != 1000:
        problems.append("Run this as the normal user (ID 1000). ./bf refuses anyone else.")
    if shutil.which("openssl") is None:
        problems.append("openssl is not installed.")
    if not SCRIPTED_AI.is_file():
        problems.append(f"Missing scripted AI helper: {SCRIPTED_AI}")
    for rel in FIXTURE_REQUIRED_FILES:
        if not (MINI_SITE_FIXTURE / rel).is_file():
            problems.append(f"Missing mini-site fixture file: {MINI_SITE_FIXTURE / rel}")

    legacy = subprocess.run(
        ["docker", "ps", "-aq", "--filter", "label=com.docker.compose.project=bug-finder"],
        capture_output=True,
        text=True,
    )
    if legacy.returncode == 0 and legacy.stdout.strip():
        problems.append("A legacy compose project named 'bug-finder' is present. Stop it first.")

    check_site = paid if require_site_repo is None else require_site_repo
    if check_site:
        if subprocess.run(
            ["git", "-C", str(site_repo), "rev-parse", "-q", "--verify", PAID_BROKEN_BRANCH],
            capture_output=True,
        ).returncode != 0:
            problems.append(f"No website branch {PAID_BROKEN_BRANCH} in {site_repo}. Pass --site-repo.")

    if paid:
        ident = identity_dir(env)
        for filename in IDENTITY_FILES:
            if not os.access(ident / filename, os.R_OK):
                problems.append(f"Cannot read {ident / filename}.")

    avail_kb = available_memory_kb()
    if avail_kb is not None:
        min_gb = 4 if paid else 2
        if avail_kb < min_gb * 1024**2:
            problems.append(
                f"Only {avail_kb / 1024**2:.1f} GB of memory is available; need at least {min_gb} GB."
            )

    if shutil.disk_usage(root).free < 12 * 1024**3:
        problems.append("Less than 12 GB of disk is free. The runner refuses tests below 10 GB.")

    return problems


def _as_text(data: bytes | str | None) -> str:
    if isinstance(data, bytes):
        return data.decode("utf-8", errors="replace")
    return data or ""


def _terminate_process_group(proc: subprocess.Popen[Any]) -> None:
    """Terminate a subprocess and its process group so child compose commands cannot race cleanup."""
    if proc.poll() is not None:
        return
    try:
        os.killpg(proc.pid, signal.SIGTERM)
    except ProcessLookupError:
        return
    try:
        proc.wait(timeout=3)
        return
    except subprocess.TimeoutExpired:
        pass
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except ProcessLookupError:
        return
    try:
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        pass


def _docker_ids(*args: str) -> list[str]:
    try:
        return docker(*args).split()
    except subprocess.CalledProcessError:
        return []


class Copy:
    """Isolated copy of the repository driven exclusively through ./bf."""

    def __init__(
        self,
        name: str,
        base: Path,
        site_repo: Path,
        evidence: Path,
        *,
        paid: bool = False,
        copies_count: int | None = None,
    ) -> None:
        self.name = name
        self.folder = base / name
        self.evidence = evidence
        self.paid = paid
        self.folder.mkdir(parents=True)

        listed = subprocess.run(
            ["git", "-C", str(ROOT), "ls-files", "--cached", "--others", "--exclude-standard", "-z"],
            capture_output=True,
            check=True,
        ).stdout
        for rel in filter(None, listed.decode("utf-8").split("\0")):
            if rel.startswith(("var/", ".git/")):
                continue
            src = ROOT / rel
            if src.is_file():
                dst = self.folder / rel
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src, dst)

        digest = hashlib.sha256(f"{self.folder}\n".encode()).hexdigest()[:8]
        self.project = f"bug-finder-{digest}"
        self.tag = digest
        self.identity = base / f"{name}-identity"
        self.identity.mkdir()
        self.customer = base / f"{name}-customer"
        self.customer.mkdir()
        (self.customer / "customer").write_text(f"{VERIFY_CUSTOMER}\n", encoding="utf-8")

        self.env = {
            k: v
            for k, v in os.environ.items()
            if not k.endswith("_API_KEY") and not k.startswith(("BF_", "COMPOSE_"))
        }
        self.env["BF_SITE_REPO"] = str(site_repo)
        self.env["BF_CUSTOMER_DIR"] = str(self.customer)
        if paid:
            self.env["BF_IDENTITY_DIR"] = str(identity_dir())
        else:
            self.env["BF_IDENTITY_DIR"] = str(self.identity)
        if copies_count is not None:
            self.env["BF_COPIES"] = str(copies_count)

    def prepare_throwaway_identity(self) -> None:
        """Create a throwaway self-signed mTLS cert and empty configs for free mode."""
        for filename in ("credential-config.json", "certificate-config.json"):
            (self.identity / filename).write_text("{}\n", encoding="utf-8")
        subprocess.run(
            [
                "openssl",
                "req",
                "-x509",
                "-newkey",
                "rsa:2048",
                "-nodes",
                "-subj",
                "/CN=verify",
                "-days",
                "60",
                "-keyout",
                str(self.identity / "private-key.pem"),
                "-out",
                str(self.identity / "certificate.pem"),
            ],
            check=True,
            capture_output=True,
        )

    def write_scripted_override(self, *, break_plan: bool) -> Path:
        """Write a temporary Compose override mounting scripted_ai.py read-only."""
        override = self.folder / "scripted.yaml"
        content = "\n".join(
            [
                "services:",
                "  bug-finder:",
                '    entrypoint: ["python", "/verify/scripted_ai.py"]',
                "    environment:",
                "      PYTHONPATH: /app",
                '      LANGSMITH_TRACING: "false"',
                f'      BF_SCRIPTED_BREAK_PLAN: "{"1" if break_plan else "0"}"',
                "    volumes:",
                f"      - {SCRIPTED_AI}:/verify/scripted_ai.py:ro",
                "",
            ]
        )
        override.write_text(content, encoding="utf-8")
        return override

    def bf(self, *args: str, extra_env: Mapping[str, str] | None = None, timeout: float | None = None) -> None:
        log_path = self.evidence / f"{self.name}-bf.log"
        with log_path.open("a", encoding="utf-8") as log:
            print(f"$ ./bf {' '.join(args)}", file=log, flush=True)
            proc = subprocess.Popen(
                ["./bf", *args],
                cwd=self.folder,
                env=self.env | dict(extra_env or {}),
                stdout=log,
                stderr=log,
                start_new_session=True,
            )
            try:
                returncode = proc.wait(timeout=timeout)
            except BaseException:
                _terminate_process_group(proc)
                raise
        if returncode != 0:
            raise RuntimeError(f"./bf {args[0]} failed in copy {self.name}; see {log_path}")

    def bf_run(
        self,
        report: str,
        *,
        extra_env: Mapping[str, str] | None = None,
        timeout: float = 600,
    ) -> subprocess.CompletedProcess[str]:
        cmd = ["./bf", "run", report]
        proc = subprocess.Popen(
            cmd,
            cwd=self.folder,
            env=self.env | dict(extra_env or {}),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            start_new_session=True,
        )
        try:
            stdout, stderr = proc.communicate(timeout=timeout)
        except subprocess.TimeoutExpired as exc:
            _terminate_process_group(proc)
            out_after, err_after = proc.communicate()
            raise subprocess.TimeoutExpired(
                cmd,
                timeout,
                output=_as_text(exc.output) + _as_text(out_after),
                stderr=_as_text(exc.stderr) + _as_text(err_after),
            ) from None
        except BaseException:
            _terminate_process_group(proc)
            raise
        return subprocess.CompletedProcess(cmd, proc.returncode, stdout, stderr)

    def left_behind(self) -> list[str]:
        """List any containers, browser sandboxes, networks, or volumes left for this copy."""
        mine = f"label=com.docker.compose.project={self.project}"
        tests = f"label=oneup.bug-finder={self.project}-website"
        items: list[str] = []
        for entry in docker("ps", "-a", "--filter", mine, "--format", "container {{.Names}}").splitlines():
            if entry.strip():
                items.append(entry)
        for entry in docker("ps", "-a", "--filter", tests, "--format", "browser test {{.Names}}").splitlines():
            if entry.strip():
                items.append(entry)
        for entry in docker("network", "ls", "--filter", mine, "--format", "network {{.Name}}").splitlines():
            if entry.strip():
                items.append(entry)
        for entry in docker("volume", "ls", "--filter", mine, "--format", "volume {{.Name}}").splitlines():
            if entry.strip():
                items.append(entry)
        return items

    def cleanup(self) -> None:
        """Stop compose services and force-clean any remaining resources for this copy.

        Safe to call more than once (re-entrant/idempotent).
        """
        if self.folder.is_dir():
            subprocess.run(["./bf", "stop"], cwd=self.folder, env=self.env, capture_output=True)
        mine = f"label=com.docker.compose.project={self.project}"
        tests = f"label=oneup.bug-finder={self.project}-website"
        stray_containers = [
            *_docker_ids("ps", "-aq", "--filter", mine),
            *_docker_ids("ps", "-aq", "--filter", tests),
        ]
        if stray_containers:
            subprocess.run(["docker", "rm", "-f", *stray_containers], capture_output=True)
        stray_networks = _docker_ids("network", "ls", "-q", "--filter", mine)
        if stray_networks:
            subprocess.run(["docker", "network", "rm", *stray_networks], capture_output=True)
        stray_volumes = _docker_ids("volume", "ls", "-q", "--filter", mine)
        if stray_volumes:
            subprocess.run(["docker", "volume", "rm", "-f", *stray_volumes], capture_output=True)


def _new_evidence_dir(root: Path = ROOT) -> Path:
    stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
    candidate = root / "var/verify" / stamp
    suffix = 1
    while candidate.exists():
        suffix += 1
        candidate = root / "var/verify" / f"{stamp}-{suffix}"
    candidate.mkdir(parents=True)
    return candidate


def _copy_var_artifacts(copy: Copy, evidence: Path) -> None:
    for subdir in ("logs", "runs", "records"):
        src = copy.folder / "var" / subdir
        if src.is_dir():
            shutil.copytree(src, evidence / subdir, dirs_exist_ok=True)


def _parse_json_stdout(stdout: str) -> tuple[dict[str, Any] | None, str | None]:
    text = stdout.strip()
    if not text:
        return None, "empty stdout"
    try:
        parsed = json.loads(text)
    except ValueError as exc:
        return None, f"invalid JSON: {exc}; tail={text[-300:]!r}"
    if not isinstance(parsed, dict):
        return None, f"expected JSON object, got {type(parsed).__name__}"
    return parsed, None


def _start_events_capture(evidence: Path) -> tuple[subprocess.Popen[str], Path]:
    log_path = evidence / "docker-events.log"
    with log_path.open("w", encoding="utf-8") as handle:
        proc = subprocess.Popen(
            [
                "docker",
                "events",
                "--filter",
                "type=container",
                *(f"--filter=event={event}" for event in ("create", "start", "die", "destroy")),
                "--format",
                '{{.TimeNano}}\t{{.Action}}\t{{.Actor.Attributes.name}}\t'
                '{{index .Actor.Attributes "com.docker.compose.project"}}\t'
                '{{index .Actor.Attributes "oneup.bug-finder"}}',
            ],
            stdout=handle,
            text=True,
        )
    return proc, log_path


def _finish_events_capture(proc: subprocess.Popen[str], log_path: Path, project: str | None) -> None:
    proc.terminate()
    try:
        proc.wait(timeout=10)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait(timeout=5)
    if log_path.is_file():
        lines = log_path.read_text(encoding="utf-8", errors="replace").splitlines()
        sandbox_label = f"{project}-website" if project else None
        ours: list[str] = []
        for line in lines:
            parts = line.split("\t")
            if len(parts) < 3 or not project:
                continue
            time_nano, action, name = parts[0], parts[1], parts[2]
            compose_project = parts[3] if len(parts) > 3 else ""
            oneup_label = parts[4] if len(parts) > 4 else ""
            if (
                compose_project == project
                or (sandbox_label is not None and oneup_label == sandbox_label)
                or name.startswith(project)
            ):
                ours.append(f"{time_nano} {action} {name}")
        log_path.write_text("\n".join(ours) + ("\n" if ours else ""), encoding="utf-8")


def _website_image_tag(site_repo: Path, branch: str, copy_folder: Path | None = None) -> str | None:
    """Return the exact bug-finder-website:<tag> built for this copy, never a wildcard."""
    if copy_folder is not None:
        current_site = copy_folder / "var/current-site.json"
        if current_site.is_file():
            try:
                tag = json.loads(current_site.read_text(encoding="utf-8")).get("site_tag")
            except (ValueError, AttributeError):
                tag = None
            if isinstance(tag, str) and re.fullmatch(r"[A-Za-z0-9_.-]+", tag):
                return f"bug-finder-website:{tag}"
    done = subprocess.run(
        ["git", "-C", str(site_repo), "rev-parse", "--verify", "--short=12", f"{branch}^{{commit}}"],
        capture_output=True,
        text=True,
    )
    if done.returncode == 0 and done.stdout.strip():
        safe_branch = re.sub(r"[^A-Za-z0-9_.-]", "-", branch)
        return f"bug-finder-website:{safe_branch}-{done.stdout.strip()}"
    return None


def _cleanup_created_images(images_before: set[str], copy: Copy, website_image: str | None) -> None:
    own_tags = {
        f"{image}:{copy.tag}"
        for image in ("bug-finder", "bug-finder-runner", "bug-finder-sandbox")
    }
    if website_image:
        own_tags.add(website_image)
    now = set(docker("images", "--format", "{{.Repository}}:{{.Tag}}").split())
    created = sorted((now - images_before) & own_tags)
    if created:
        subprocess.run(["docker", "rmi", *created], capture_output=True)


def _git_is_dirty(root: Path = ROOT) -> bool:
    done = subprocess.run(
        ["git", "-C", str(root), "status", "--porcelain"],
        capture_output=True,
        text=True,
    )
    if done.returncode != 0:
        return True
    return bool(done.stdout.strip())


def _check_record(
    copy: Copy,
    check: CheckFn,
    before: set[str],
    *,
    prefix: str,
    ending: str,
    steps: range,
    has_files: bool,
    run_id: str | None = None,
) -> None:
    record, problem = new_record(copy.folder, before)
    check(f"{prefix}run saved one record", record is not None, problem)
    if record is not None:
        for label, passed, detail in evaluate_record(record, ending=ending, steps=steps, has_files=has_files, run_id=run_id):
            check(f"{prefix}{label}", passed, detail)


def drive_free(
    copy: Copy,
    check: CheckFn,
    *,
    repeat: int,
    break_plan: bool,
) -> dict[str, Any]:
    """Run planted-bug and non-bug cases in free scripted mode against fixtures/mini-site/."""
    copy.prepare_throwaway_identity()
    copy.write_scripted_override(break_plan=break_plan)
    run_env = {"COMPOSE_FILE": "compose.yaml:scripted.yaml"}

    t0 = time.monotonic()
    copy.bf("build")
    build_seconds = time.monotonic() - t0

    t1 = time.monotonic()
    copy.bf("start", "main")
    start_seconds = time.monotonic() - t1

    iterations: list[dict[str, float]] = []
    last_usage: dict[str, Any] | None = None

    for idx in range(1, repeat + 1):
        prefix = f"[iter {idx}/{repeat}] " if repeat > 1 else ""
        iter_start = time.monotonic()

        records_before = record_names(copy.folder)
        bug_start = time.monotonic()
        bug_done = copy.bf_run(MINI_BUG_REPORT, extra_env=run_env, timeout=300)
        bug_seconds = time.monotonic() - bug_start

        (copy.evidence / f"iter-{idx}-bug-answer.json").write_text(bug_done.stdout, encoding="utf-8")
        (copy.evidence / "bug-answer.json").write_text(bug_done.stdout, encoding="utf-8")
        check(f"{prefix}planted-bug ./bf run exited 0", bug_done.returncode == 0, bug_done.stderr[-1000:])
        bug_payload, bug_err = _parse_json_stdout(bug_done.stdout)
        check(f"{prefix}planted-bug output is valid JSON", bug_payload is not None, bug_err)
        if bug_payload is not None:
            for label, passed, detail in evaluate_bug_answer(
                bug_payload,
                expected_file=MINI_EXPECTED_FILE,
                expected_failed_step=MINI_EXPECTED_FAILED_STEP,
            ):
                check(f"{prefix}{label}", passed, detail)
        _check_record(
            copy, check, records_before, prefix=f"{prefix}planted-bug ",
            ending="tested", steps=range(3, 4) if break_plan else range(4, 5), has_files=True,
            run_id=bug_payload.get("run_id") if bug_payload else None,
        )

        bug_log = parse_log_path_from_stderr(bug_done.stderr)
        bug_usage = extract_usage_from_log(bug_log) if bug_log else extract_usage_from_logs(copy.folder / "var/logs")
        check(f"{prefix}planted-bug run logged token usage", bool(bug_usage), "missing usage event")
        if bug_usage:
            last_usage = bug_usage
            (copy.evidence / "usage.json").write_text(json.dumps(bug_usage, indent=2) + "\n", encoding="utf-8")

        records_before = record_names(copy.folder)
        non_bug_start = time.monotonic()
        non_bug_done = copy.bf_run(NON_BUG_REPORT, extra_env=run_env, timeout=300)
        non_bug_seconds = time.monotonic() - non_bug_start

        (copy.evidence / f"iter-{idx}-non-bug-answer.json").write_text(non_bug_done.stdout, encoding="utf-8")
        (copy.evidence / "non-bug-answer.json").write_text(non_bug_done.stdout, encoding="utf-8")
        check(f"{prefix}non-bug ./bf run exited 0", non_bug_done.returncode == 0, non_bug_done.stderr[-1000:])
        non_bug_payload, non_bug_err = _parse_json_stdout(non_bug_done.stdout)
        check(f"{prefix}non-bug output is valid JSON", non_bug_payload is not None, non_bug_err)
        if non_bug_payload is not None:
            for label, passed, detail in evaluate_non_bug_answer(non_bug_payload):
                check(f"{prefix}{label}", passed, detail)
        _check_record(
            copy, check, records_before, prefix=f"{prefix}non-bug ", ending="stopped_after_reading", steps=range(1, 2), has_files=False
        )

        iter_total = time.monotonic() - iter_start
        iterations.append(
            {
                "iteration": float(idx),
                "bug_seconds": bug_seconds,
                "non_bug_seconds": non_bug_seconds,
                "total_seconds": iter_total,
            }
        )

    timings = summarize_timings(iterations, build_seconds=build_seconds, start_seconds=start_seconds)
    if repeat > 1:
        print(
            f"TIMING  repeat={repeat} median={timings['median_seconds']}s "
            f"min={timings['min_seconds']}s max={timings['max_seconds']}s "
            f"spread={timings['spread_seconds']}s limiter={timings['observed_limiter']}",
            flush=True,
        )
    return {"timings": timings, "usage": last_usage, "cost_usd": 0.0}


def drive_paid(
    copy: Copy,
    check: CheckFn,
    *,
    mode: str,
    branch: str,
) -> dict[str, Any]:
    """Run one opt-in live AI analysis (--mode micro or --mode full) using real credentials."""
    t0 = time.monotonic()
    copy.bf("build")
    build_seconds = time.monotonic() - t0

    t1 = time.monotonic()
    copy.bf("start", branch)
    start_seconds = time.monotonic() - t1

    report_text = NON_BUG_REPORT if mode == "micro" else PAID_BUG_REPORT
    records_before = record_names(copy.folder)
    run_start = time.monotonic()
    done: subprocess.CompletedProcess[str] | None = None
    timed_out = False
    try:
        done = copy.bf_run(report_text, timeout=600)
    except subprocess.TimeoutExpired as exc:
        timed_out = True
        stdout = exc.stdout.decode("utf-8", errors="replace") if isinstance(exc.stdout, bytes) else (exc.stdout or "")
        (copy.evidence / "answer.json").write_text(stdout, encoding="utf-8")
        check("./bf run finished within 600s", False, "timed out after 600s")
    finally:
        copy.bf("stop")
        _copy_var_artifacts(copy, copy.evidence)

    run_seconds = time.monotonic() - run_start
    print(f"INFO  paid --mode {mode} took {run_seconds:.1f}s", flush=True)

    usage = extract_usage_from_logs(copy.evidence / "logs")
    if done is not None:
        (copy.evidence / "answer.json").write_text(done.stdout, encoding="utf-8")
        log_from_stderr = parse_log_path_from_stderr(done.stderr)
        if log_from_stderr is not None:
            copied_log = copy.evidence / "logs" / log_from_stderr.name
            usage = extract_usage_from_log(copied_log) or usage

    usd = 0.0
    check("the app recorded token usage", bool(usage), "no usage event in logs, so cost is unknown")
    if usage:
        (copy.evidence / "usage.json").write_text(json.dumps(usage, indent=2) + "\n", encoding="utf-8")
        usd = cost(usage)
        print(f"COST  ${usd:.6f} (recorded tokens x list price)", flush=True)
        for line in format_usage_lines(usage):
            print(line, flush=True)

    if done is not None and not timed_out:
        check("./bf run exited 0", done.returncode == 0, done.stderr[-1500:])
        payload, parse_err = _parse_json_stdout(done.stdout)
        check("./bf run output is valid JSON", payload is not None, parse_err)
        if payload is not None:
            if mode == "micro":
                for label, passed, detail in evaluate_non_bug_answer(payload):
                    check(label, passed, detail)
            else:
                for label, passed, detail in evaluate_bug_answer(payload, expected_file=PAID_EXPECTED_FILE):
                    check(label, passed, detail)
        if mode == "micro":
            _check_record(copy, check, records_before, prefix="", ending="stopped_after_reading", steps=range(1, 2), has_files=False)
        else:
            _check_record(
                copy, check, records_before, prefix="", ending="tested", steps=range(4, 21), has_files=True,
                run_id=payload.get("run_id") if payload else None,
            )

    return {
        "timings": {
            "build_seconds": round(build_seconds, 2),
            "start_seconds": round(start_seconds, 2),
            "run_seconds": round(run_seconds, 2),
        },
        "usage": usage,
        "cost_usd": round(usd, 6),
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    p_doc = sub.add_parser("doctor", help="Check prerequisites without running containers.")
    p_doc.add_argument("--paid", action="store_true", help="Also check real credentials and website repo.")
    p_doc.add_argument("--site-repo", help="Website repository path (default: auto-discovered).")

    p_run = sub.add_parser("run", help="Free end-to-end verification using fixtures/mini-site/ and scripted_ai.py.")
    p_run.add_argument("--repeat", type=int, default=1, help="Number of iterations to run (default: 1).")
    p_run.add_argument(
        "--break-plan",
        action="store_true",
        help="Set BF_SCRIPTED_BREAK_PLAN=1 so the planted bug is missed; must exit non-zero.",
    )

    p_paid = sub.add_parser("paid", help="Opt-in live AI verification using real credentials.")
    p_paid.add_argument("--mode", choices=["micro", "full"], required=True, help="micro (~$0.001) or full (~$0.06).")
    p_paid.add_argument("--site-repo", help="Website repository path (default: auto-discovered).")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)

    if args.command == "doctor":
        site_repo = find_site_repo(args.site_repo)
        problems = doctor(site_repo, paid=args.paid)
        if problems:
            print("Not ready:", *problems, sep="\n- ")
            return 2
        print("Ready.")
        return 0

    if args.command == "run" and args.repeat < 1:
        print("Not ready:\n- --repeat must be at least 1.")
        return 2

    paid = args.command == "paid"
    mode = args.mode if paid else "scripted"
    explicit_site = getattr(args, "site_repo", None)
    site_repo = find_site_repo(explicit_site)
    require_site = paid and (mode == "full" or bool(explicit_site))

    if problems := doctor(site_repo, paid=paid, require_site_repo=require_site):
        print("Not ready:", *problems, sep="\n- ")
        return 2

    began = time.monotonic()
    evidence = _new_evidence_dir()
    rows: list[dict[str, Any]] = []
    break_plan = bool(getattr(args, "break_plan", False))
    repeat = int(getattr(args, "repeat", 1))

    def check(what: str, passed: bool, detail: object = None) -> None:
        rows.append({"check": what, "passed": bool(passed), "detail": None if passed else detail})
        suffix = "" if passed or not detail else f"\n      {detail}"
        print(f"{'PASS' if passed else 'FAIL'}  {what}{suffix}", flush=True)

    images_before = set(docker("images", "--format", "{{.Repository}}:{{.Tag}}").split())
    base = Path(tempfile.mkdtemp(prefix="verify-", dir=evidence))
    copy: Copy | None = None
    copy_site_repo: Path | None = None
    copy_branch = "main"
    events_proc: subprocess.Popen[str] | None = None
    events_log: Path | None = None
    records_found = 0
    details: dict[str, Any] = {}
    terminated_by: int | None = None
    cleanup_started = False

    managed_signals = (signal.SIGTERM, signal.SIGHUP)
    prev_handlers = {sig: signal.getsignal(sig) for sig in managed_signals}

    def _handle_signal(signum: int, _frame: Any) -> None:
        nonlocal terminated_by
        if cleanup_started or terminated_by is not None:
            return
        terminated_by = signum
        raise _TerminatedBySignal(signum)

    for sig in managed_signals:
        signal.signal(sig, _handle_signal)

    try:
        events_proc, events_log = _start_events_capture(evidence)
        if paid and (mode == "full" or explicit_site):
            copy_site_repo = site_repo
            copy_branch = PAID_BROKEN_BRANCH
            copies_count = 1 if mode == "micro" else None
            copy = Copy("paid", base, site_repo, evidence, paid=True, copies_count=copies_count)
            details = drive_paid(copy, check, mode=mode, branch=PAID_BROKEN_BRANCH)
        elif paid:
            fixture_repo = make_fixture_repo(MINI_SITE_FIXTURE, base / "mini-site-repo")
            copy_site_repo = fixture_repo
            copy_branch = "main"
            copy = Copy("paid-micro", base, fixture_repo, evidence, paid=True, copies_count=1)
            details = drive_paid(copy, check, mode="micro", branch="main")
        else:
            fixture_repo = make_fixture_repo(MINI_SITE_FIXTURE, base / "mini-site-repo")
            copy_site_repo = fixture_repo
            copy_branch = "main"
            copy = Copy("free", base, fixture_repo, evidence, paid=False, copies_count=1)
            details = drive_free(copy, check, repeat=repeat, break_plan=break_plan)
    except _TerminatedBySignal as exc:
        terminated_by = exc.signum
        check("the run reached its end", False, str(exc))
    except KeyboardInterrupt:
        terminated_by = signal.SIGINT
        check("the run reached its end", False, "interrupted by SIGINT")
    except Exception as exc:
        check("the run reached its end", False, f"{type(exc).__name__}: {exc}")
    finally:
        cleanup_started = True
        try:
            if copy is not None:
                website_image = (
                    _website_image_tag(copy_site_repo, copy_branch, copy.folder)
                    if copy_site_repo is not None
                    else None
                )
                records_found = count_records(copy.folder)
                _copy_var_artifacts(copy, evidence)
                copy.cleanup()
                if events_proc is not None and events_log is not None:
                    _finish_events_capture(events_proc, events_log, copy.project)
                _cleanup_created_images(images_before, copy, website_image)
            elif events_proc is not None and events_log is not None:
                _finish_events_capture(events_proc, events_log, None)
            shutil.rmtree(base, ignore_errors=True)
        finally:
            for sig, handler in prev_handlers.items():
                signal.signal(sig, handler)

    left = copy.left_behind() if copy is not None else []
    check("nothing is left after the clean-up", not left, left)
    print(f"INFO  var/records files: {records_found}", flush=True)

    commit = subprocess.run(
        ["git", "-C", str(ROOT), "rev-parse", "HEAD"],
        capture_output=True,
        text=True,
    ).stdout.strip()
    dirty = _git_is_dirty(ROOT)
    failed = sum(not row["passed"] for row in rows)
    passed_count = len(rows) - failed
    total_seconds = round(time.monotonic() - began, 2)

    negative_control_verified: bool | None = None
    negative_control_message: str | None = None
    if break_plan:
        negative_control_verified, negative_control_message = check_negative_control(
            rows, repeat=repeat, expected_file=MINI_EXPECTED_FILE
        )

    report: dict[str, Any] = {
        "command": args.command,
        "mode": mode,
        "break_plan": break_plan,
        "repeat": repeat,
        "commit": commit,
        "dirty": dirty,
        "seconds": total_seconds,
        "passed": passed_count,
        "failed": failed,
        "records_found": records_found,
        "timings": details.get("timings"),
        "usage": details.get("usage"),
        "cost_usd": details.get("cost_usd", 0.0),
        "checks": rows,
    }
    if break_plan:
        report["negative_control_verified"] = bool(negative_control_verified)
    (evidence / "report.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(f"\n{passed_count} passed, {failed} failed ({len(rows)} total) in {total_seconds}s. Evidence: {evidence}")
    if break_plan and negative_control_message is not None:
        print(negative_control_message, flush=True)
        if terminated_by is not None:
            return 128 + terminated_by
        return 1 if negative_control_verified else 2
    if terminated_by is not None:
        return 128 + terminated_by
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
