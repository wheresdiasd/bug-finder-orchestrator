---
name: verify-mypy-ci
description: Verify the bug-finder-orchestrator mypy type-checking CI gate, surrounding lint/audit/test checks, and negative type-error detection without mutating the repo. Use when verifying ONE-13 or any change to [tool.mypy], .github/workflows/tests.yml, or typed modules in src/ and prompt_checks/.
---

# Verify Mypy CI Gate

Verify the repository's static type-checking CI gate and matching `.github/workflows/tests.yml` checks using `uv` against the existing virtual environment.

## Launch

This is a short-lived CLI verification workflow with no long-running server.

- Working directory: repo root (e.g. `$HOME/.local/share/bug-finder-audit-worktrees/one-13-mypy-ci`).
- Sync locked dependencies if `.venv` is missing or stale:
  ```bash
  uv sync --locked
  ```
- When `.venv` is already synced (typical worktree run), skip syncing and run commands with `--no-sync`.
- Ready condition: `.venv` exists and `uv run --no-sync mypy --version` exits `0`.
- Isolation: read-only checks can run concurrently; give each run its own temp file names in `/tmp/` and evidence directory if running side by side.

## Doctor

Run one read-only check before driving:

```bash
test -d .venv && test -f pyproject.toml && test -f .github/workflows/tests.yml \
  && uv run --no-sync mypy --version \
  && uv run --no-sync ruff --version \
  && uv run --no-sync pip-audit --version
```

Pass criteria: exit `0` with versions printed for `mypy` (`>=1.15.0`), `ruff` (`>=0.11.0`), and `pip-audit` (`>=2.9.0`).

## Drive

Follow the exact CI step order in `.github/workflows/tests.yml`:

1. `uv sync --locked` (performed in Launch when needed)
2. `uv run --no-sync ruff check src tests prompt_checks`
3. `uv run --no-sync mypy`
4. Audit locked dependencies:
   ```bash
   REQ_FILE=$(mktemp /tmp/one13-req-XXXXXX.txt)
   uv export --quiet --frozen --no-emit-project -o "$REQ_FILE"
   uv run --no-sync pip-audit --disable-pip -r "$REQ_FILE"
   ```
5. `uv run --no-sync pytest -q`

Also run a negative type-error probe without mutating any repo file:

```bash
PROBE_FILE=$(mktemp /tmp/one13-mypy-probe-XXXXXX.py)
cat <<'EOF' > "$PROBE_FILE"
def add_one(x: int) -> int:
    return x + 1

bad: str = add_one(1)
EOF
uv run --no-sync mypy --config-file pyproject.toml "$PROBE_FILE"
```

Expected: `mypy` exits non-zero (`1`) reporting an incompatible assignment (`int` assigned to `str`).

See [features/typecheck-gate.md](features/typecheck-gate.md) for the mapped feature checklist and gotchas.

### Key config facts

- `explicit_package_bases = true` in `[tool.mypy]` is required because `src/` has no `__init__.py` while `src/orchestrator/__init__.py` and `src/sandbox/__init__.py` exist (`[tool.uv] package = false`). Without it, `mypy` fails immediately with `Source file found twice under different module names: "orchestrator.classify" and "src.orchestrator.classify"`.
- `files = ["src", "prompt_checks"]` excludes `tests/` because `tests/` currently has mypy errors under the strict settings (325 errors in 21 of 24 files from `uv run --no-sync mypy tests`, mostly `explicit-any`, `arg-type`, and `attr-defined`, from test doubles and monkeypatched methods).

## Evidence

Write proof artifacts to `$HOME/.local/share/bug-finder-verification-evidence/ONE-13/`:

- `mypy_output.txt` (stdout, stderr, exit code for `uv run --no-sync mypy`; expects `Success: no issues found in 38 source files`)
- `ruff_output.txt` (stdout, stderr, exit code for `uv run --no-sync ruff check src tests prompt_checks`)
- `pip_audit_output.txt` (stdout, stderr, exit code for locked `pip-audit`)
- `pytest_output.txt` (stdout, stderr, exit code for `uv run --no-sync pytest -q`)
- `negative_probe.txt` (probe snippet, command, output, and non-zero exit code)
- `summary.txt` (timestamp, commit SHA, branch, per-step pass/fail and exit codes, and `git status -s` confirming no repo mutation)

Proof standards:

- Exercise the real `uv run --no-sync <tool>` commands against `pyproject.toml` rather than overriding flags to hide failures.
- Capture both command output and exit code for every step.
- Verify no tracked or untracked repo files were modified by the negative probe.
- Confirm all six evidence files remain readable after Cleanup.

## Cleanup

Delete temporary `/tmp/` scratch files created by the run (the exported `requirements.txt` and the negative probe `.py` file). Do not remove `$HOME/.local/share/bug-finder-verification-evidence/ONE-13/` or the git worktree.

```bash
rm -f "${REQ_FILE:-}" "${PROBE_FILE:-}"
```

After cleanup, verify evidence survives:

```bash
ls -la $HOME/.local/share/bug-finder-verification-evidence/ONE-13/
```

## Helpers

No extra helper scripts are shipped; all checks use the repo's `uv` environment and standard shell commands directly.
