---
name: verify-sandbox-entrypoint
description: Verify that src/sandbox/container_entry.py is the sole Playwright entrypoint in src/, legacy runner.py and repro_checkout.py files and references are removed, and tests/test_repro_runner.py exercises run_container_repro against demo_app.
---

# Verify Sandbox Entrypoint

Run the stdlib-only verification script from the repo root (or pass `--repo-root`):

```bash
python3 .agents/skills/verify-sandbox-entrypoint/scripts/verify_sandbox_entrypoint.py --repo-root .
```

Pass `--json` for machine-readable output:

```bash
python3 .agents/skills/verify-sandbox-entrypoint/scripts/verify_sandbox_entrypoint.py --repo-root . --json
```

Pass `--run-pytest` to also run the live Chromium end-to-end test (`tests/test_repro_runner.py`) against `demo_app`:

```bash
python3 .agents/skills/verify-sandbox-entrypoint/scripts/verify_sandbox_entrypoint.py --repo-root . --run-pytest
```

## Checks

1. `legacy_files_absent`: Fails if `src/sandbox/runner.py` or `src/sandbox/repro_checkout.py` still exists.
2. `no_legacy_references`: Fails if any file under `src/`, `tests/`, `docker/`, or `prompt_checks/` references `src.sandbox.runner`, `run_repro`, or `repro_checkout` (ignoring unrelated modules such as `src.sandbox.runner_client`, `src.sandbox.runner_service`, and `run_reproduce`).
3. `single_sync_playwright_entrypoint`: Fails if `src/sandbox/container_entry.py` is missing or if any other `.py` file under `src/` imports `sync_playwright`.
4. `repro_runner_test_uses_container_entry`: Fails if `tests/test_repro_runner.py` is missing, fails to parse, or does not import and call `run_container_repro` in a test function.
5. `pytest_repro_runner` (only when `--run-pytest` is passed): Runs `uv run --directory <repo-root> pytest -q tests/test_repro_runner.py`, launching `demo_app` on an ephemeral localhost port and executing a `ValidatedScript`-checked `repro.py` through `run_container_repro` in real headless Chromium. The test asserts exit code `1`, valid `result.json`, `PageEvidence`-valid `page_evidence.json`, 500 errors in `console.json` and `network_errors.json`, and non-empty `failure.png`, `trace.zip`, `error.txt`, and `.heartbeat`. Pytest tears down the ephemeral server and temporary directory automatically.

## Interpreting results

- Exit `0`: Every check passed (`[PASS]`, JSON `"ok": true`).
- Exit `1`: One or more checks failed (`[FAIL]`, JSON `"ok": false`). Fix every listed finding and rerun until exit `0`.
