# Typecheck CI gate

The typecheck CI gate runs `mypy` on `src/` and `prompt_checks/` inside the locked `uv` environment so type errors fail pull requests and pushes to `main` alongside `ruff`, `pip-audit`, and `pytest`.

## Sub-features

- `mypy-clean`: `uv run --no-sync mypy` checks all 38 files in `src/` and `prompt_checks/` and exits `0`.
- `ci-parity`: `.github/workflows/tests.yml` runs checks in exact order: `uv sync --locked`, `ruff check src tests prompt_checks`, `mypy`, locked `pip-audit`, `pytest -q`.
- `negative-probe`: running `mypy --config-file pyproject.toml` on a temp file with a real type mismatch exits non-zero.
- `config-guard`: `[tool.mypy]` sets `explicit_package_bases = true`, `python_version = "3.11"`, `strict = true`, `disallow_any_explicit = true`, and `disallow_any_decorated = true`. `[tool.pydantic-mypy]` sets `init_typed = true` and `init_forbid_extra = true`.

## How to get to it (user POV)

- Open a pull request or push to `main` to trigger `.github/workflows/tests.yml` (job `tests`).
- Run `uv run --no-sync mypy` locally from the repository root after `uv sync --locked`.
- Run the full local CI sequence matching `.github/workflows/tests.yml`.

## Driving it with uv

Preconditions:

- Repo root contains `.venv`, `pyproject.toml`, and `.github/workflows/tests.yml`.
- Doctor passes for `mypy`, `ruff`, and `pip-audit`.
- Evidence directory `$HOME/.local/share/bug-finder-verification-evidence/ONE-13/` is writable.

- **Lint (`ruff`).** Run `uv run --no-sync ruff check src tests prompt_checks`. Exit `0` with `All checks passed!`.
- **Typecheck (`mypy`).** Run `uv run --no-sync mypy`. Exit `0` with `Success: no issues found in 38 source files`.
- **Dependency audit (`pip-audit`).** Export `uv export --quiet --frozen --no-emit-project -o "$REQ_FILE"` (where `REQ_FILE` is under `/tmp/`), then run `uv run --no-sync pip-audit --disable-pip -r "$REQ_FILE"`. Exit `0` with `No known vulnerabilities found`.
- **Tests (`pytest`).** Run `uv run --no-sync pytest -q`. Exit `0` with all tests passing (note any skipped browser test if Chrome is unavailable).
- **Negative probe.** Create a temp `.py` file under `/tmp/` assigning an `int` return value to a `str`-annotated variable, then run `uv run --no-sync mypy --config-file pyproject.toml "$PROBE_FILE"`. Exit `1` with an `[assignment]` error.
- **Proof and cleanup.** Save stdout, stderr, and exit codes to `$HOME/.local/share/bug-finder-verification-evidence/ONE-13/`, delete `$REQ_FILE` and `$PROBE_FILE`, and confirm all evidence files still exist.

## Gotchas

- `explicit_package_bases = true` is mandatory. Because `src/` has no `__init__.py` while `src/orchestrator/__init__.py` and `src/sandbox/__init__.py` exist, disabling it aborts immediately with `Source file found twice under different module names: "orchestrator.classify" and "src.orchestrator.classify"`.
- `tests/` is intentionally excluded from `[tool.mypy].files` (`files = ["src", "prompt_checks"]`). Running `uv run --no-sync mypy tests` currently reports 325 errors in 21 of 24 test files under the strict settings (mostly `explicit-any`, `arg-type`, and `attr-defined`, from test doubles and monkeypatched methods). Do not widen `files` as part of unrelated verification.
- The CI step exports requirements to `$RUNNER_TEMP/requirements.txt`; locally, export to a temp file in `/tmp/` and delete it in cleanup rather than writing into the repo root.
- Always pass `--no-sync` when running against an already-synced worktree `.venv`, and never create the negative probe file inside the repository tree.
- One test in `pytest` opens the demo shop in Chrome (matching GitHub's runner image); report its real exit status and output if a local environment differs.
