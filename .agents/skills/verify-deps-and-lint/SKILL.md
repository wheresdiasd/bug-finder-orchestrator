---
name: verify-deps-and-lint
description: Verify CI lint (ruff), locked pip-audit workflow wiring, pyproject.toml optional dependency deduplication, and OPTIONAL_PROVIDER_EXTRAS alignment in bug-finder-orchestrator.
---

# Verify Dependencies and Lint

Run the stdlib-only verification script from the repo root (or pass `--repo-root`):

```bash
python3 .agents/skills/verify-deps-and-lint/scripts/verify_deps_and_lint.py --repo-root .
```

Pass `--json` for machine-readable output:

```bash
python3 .agents/skills/verify-deps-and-lint/scripts/verify_deps_and_lint.py --repo-root . --json
```

## Checks

1. `ruff_and_audit_dev_config`: Fails if `pyproject.toml` omits `[tool.ruff.lint]` or omits `ruff` or `pip-audit` from `[dependency-groups] dev`.
2. `no_duplicate_optional_deps`: Fails if any extra in `pyproject.toml` `[project.optional-dependencies]` duplicates a core dependency already listed in `[project.dependencies]`.
3. `ci_ruff_and_locked_pip_audit`: Fails if `.github/workflows/tests.yml` omits `ruff check`, invokes bare `uvx pip-audit`, or fails to run `pip-audit -r` against a requirements file exported with `uv export --frozen` (or `--locked`).
4. `optional_provider_extras_alignment`: Fails if `OPTIONAL_PROVIDER_EXTRAS` in `src/orchestrator/models.py` contains a provider whose row in the module docstring table is marked `Default dep? yes`.

## Live Tooling Smoke Check

To execute the configured lint and locked advisory audit locally without leaving scratch files behind:

```bash
uv sync --locked
uv run --no-sync ruff check src tests prompt_checks
tmp_req="$(mktemp)"
trap 'rm -f "$tmp_req"' EXIT
uv export --quiet --frozen --no-emit-project -o "$tmp_req"
uv run --no-sync pip-audit --disable-pip -r "$tmp_req"
```

## Interpreting results

- Exit `0`: Every check passed (`[PASS]`, JSON `"ok": true`).
- Exit `1`: One or more checks failed (`[FAIL]`, JSON `"ok": false`). Fix every listed finding and rerun until exit `0`.
