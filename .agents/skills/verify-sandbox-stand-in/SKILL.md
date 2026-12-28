---
name: verify-sandbox-stand-in
description: Verify that the sandbox Turnstile stand-in toggle is controlled strictly via trusted runner startup env (compose.yaml and runner_service.py), cannot be set via socket payloads, and is covered by tests/test_container_safety.py.
---

# Verify Sandbox Stand-In

Run the stdlib-only verification script from the repo root (or pass `--repo-root`):

```bash
python3 .agents/skills/verify-sandbox-stand-in/scripts/verify_sandbox_stand_in.py --repo-root .
```

Pass `--json` for machine-readable output:

```bash
python3 .agents/skills/verify-sandbox-stand-in/scripts/verify_sandbox_stand_in.py --repo-root . --json
```

To verify runtime test coverage alongside static contract checks, run:

```bash
uv run pytest -q tests/test_container_safety.py
```

## Checks

1. `runner_service_toggle`: Fails if `src/sandbox/runner_service.py` hardcodes `turnstile_stand_in=True`, omits `settings.get("BF_TURNSTILE_STAND_IN") == "1"` in `build_docker_command(...)`, fails to load `BF_TURNSTILE_STAND_IN` optionally via `os.getenv("BF_TURNSTILE_STAND_IN", ...)` in `main()`, or makes `BF_TURNSTILE_STAND_IN` a required `os.environ[...]` key.
2. `runner_service_fields`: Fails if `FIELDS` in `src/sandbox/runner_service.py` is not exactly `{"action", "run_id", "attempt", "script"}`.
3. `compose_runner_env`: Fails if `compose.yaml` does not configure `BF_TURNSTILE_STAND_IN` under `services.runner.environment` (preserving `${BF_TURNSTILE_STAND_IN:-1}`) or introduces any `_MODEL` override anywhere in `compose.yaml`.
4. `container_safety_tests`: Fails if `tests/test_container_safety.py` does not test both the `BF_TURNSTILE_STAND_IN` runner toggle (omitted default, `"1"`, and `"0"`) and refusal of `turnstile_stand_in` in socket payloads.

## Interpreting results

- Exit `0`: Every check passed (`[PASS]`, JSON `"ok": true`).
- Exit `1`: One or more checks failed (`[FAIL]`, JSON `"ok": false`). Fix every listed finding and rerun until exit `0`.
