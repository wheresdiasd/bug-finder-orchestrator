# Mypy CI verification map

This directory is the maintained source for verifying the `bug-finder-orchestrator` mypy type-checking CI gate. Read this index before running checks, then follow the matching feature file.

## Baseline preconditions

- Work in the target checkout (for ONE-13: `/home/dev/.local/share/bug-finder-audit-worktrees/one-13-mypy-ci` on branch `ci/one-13-add-mypy`).
- `.venv` is synced from `uv.lock` (`uv sync --locked`).
- `pyproject.toml` and `.github/workflows/tests.yml` are present.
- Doctor check passes (`mypy`, `ruff`, and `pip-audit` all report versions via `uv run --no-sync`).
- Zero live LLM calls and zero secrets required.

## Driving conventions

- Run commands verbatim from the repo root with `uv run --no-sync`.
- Follow the exact step order in `.github/workflows/tests.yml`:
  1. `uv sync --locked`
  2. `uv run --no-sync ruff check src tests prompt_checks`
  3. `uv run --no-sync mypy`
  4. `uv export --quiet --frozen --no-emit-project -o "$REQ_FILE"` then `uv run --no-sync pip-audit --disable-pip -r "$REQ_FILE"`
  5. `uv run --no-sync pytest -q`
- Place scratch files only in `/tmp/` and delete them in cleanup.
- Store proof artifacts in `/home/dev/.local/share/bug-finder-verification-evidence/ONE-13/` and keep them after cleanup.

## Feature entry contract

Each feature file starts with an H1 title and one summary paragraph, then uses four H2 sections in order:

1. `Sub-features`
2. `How to get to it (user POV)`
3. `Driving it with <harness>`
4. `Gotchas`

## Features

- [Typecheck CI gate](./typecheck-gate.md) covers `mypy` execution over `src/` and `prompt_checks/`, surrounding CI steps (`ruff`, `pip-audit`, `pytest`), and a negative type-error probe.
