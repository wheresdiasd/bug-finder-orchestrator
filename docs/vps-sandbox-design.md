# Container Sandbox Design

This document describes how the Bug Finder Orchestrator runs untrusted browser checks inside disposable Playwright Docker containers, isolating them from host secrets, networks, and filesystems.

## 1. Trust Boundaries

The orchestrator never runs Playwright scripts directly on the host or in its own container. Model API calls are outbound HTTPS requests made only by the orchestrator.

- **`bug-finder` container (`compose.yaml`):** Holds the Google identity certificate read-only at `/run/identity`, loads keys into memory via `src/orchestrator/keys.py`, and calls model APIs and LangSmith. It has no Docker access and mounts run directories read-only.
- **`runner` container (`src/sandbox/runner_service.py`):** The only component with `/var/run/docker.sock`. It has no keys and `network_mode: none`. It validates requests on a private Unix socket (`BF_RUNNER_SOCKET`), derives attempt paths from validated `run_id` and `attempt` numbers, enforces disk and output caps (`500 MiB`, `2000` files, `10 GiB` minimum free space), and cleans up leftover containers labeled `oneup.bug-finder=<website>`.
- **Browser sandbox container (`docker/playwright-sandbox/Dockerfile`):** Runs one attempt against a single isolated `website` copy (`--network container:<website>`) or an explicit `PLAYWRIGHT_DOCKER_NETWORK`, never `--network=host`. Without a chosen network, `src/sandbox/launch.py` passes `--network none`.

## 2. Core Modules

- `src/sandbox/script_validator.py`: Parses each script with `ast` into a `ValidatedScript`. Requires `def repro(page, target_url)`, allows only `playwright`, `re`, `urllib`, and `__future__` imports, and rejects `assert`, `raise`, `while`, extra functions/classes, `eval`/`exec`/`compile`/`open`/`__import__`/`input`/`breakpoint`, `.wait_for_timeout()`, and `.sleep()`.
- `src/sandbox/launch.py`: Standard-library-only launcher that builds hardened `docker run` flags, strips the environment via `docker_environment()`, and monitors `.heartbeat` updates.
- `src/sandbox/docker_runner.py`: Host wrapper (`run_in_docker`). Accepts only `ValidatedScript`, routes through `src/sandbox/runner_client.py` when `BF_RUNNER_SOCKET` is set or invokes `launch.py` directly otherwise, and parses results into a typed `ReproProof`.
- `src/sandbox/container_entry.py`: Runs inside `docker/playwright-sandbox/Dockerfile` (base image `mcr.microsoft.com/playwright/python`, kept aligned with `uv.lock`). Captures browser telemetry, writes artifacts, and maps outcomes to strict exit codes.
- `src/sandbox/safe_results.py`: Reads artifact files using `O_NOFOLLOW`, rejecting symlinks, non-regular files, and text files over `2 MiB`.

## 3. Container Isolation Settings

| Setting | Value / Flag | Purpose |
| --- | --- | --- |
| Lifecycle | `--rm --pull=never --log-driver=none` | Destroys container on exit without pulling or retaining Docker logs |
| Root filesystem | `--read-only --tmpfs /tmp:rw,noexec,nosuid,size=512m` | Blocks persistent writes and execution in `/tmp` |
| Privileges | `--cap-drop=ALL --security-opt no-new-privileges --user <uid:gid>` | Drops capabilities and refuses root (`0` or `root` raises `ValueError`) |
| Resource limits | `--memory=2g --cpus=1 --pids-limit=512 --ulimit fsize=209715200` | Caps RAM, CPU, PIDs, and individual file size (`200 MiB`) |
| Timeouts | `30s` idle (`.heartbeat`), `300s` max, `330s` in-container `timeout -s KILL` | Stops hung or orphaned browser containers and maps them to `env_error` |
| Network | `--network container:<website>`, explicit bridge, or `none` | Never allows `--network=host`; blocks outbound internet by default |
| Mount | `<attempt_dir>:/work:rw` only | Exposes only `repro.py` and writable `artifacts/` |
| Browser timeouts | `10s` action, `15s` navigation | Set in `container_entry.py`; optional `BF_TURNSTILE_STAND_IN=1` mocks Turnstile |

In `compose.yaml`, `runner` limits concurrency to the pool of `website` copies (`BF_COPIES`, default `5`) and restarts a copy before each test so state never leaks across attempts. Each attempt writes to its own `<run_id>/attempt_N/` directory containing `repro.py` and `artifacts/` (`console.json`, `network_errors.json`, `result.json`, `trace.zip`, plus `failure.png`, `error.txt`, and `page_evidence.json` when a step fails). A test that never starts a browser leaves fewer files.

## 4. Exit Code and Proof Contract

This section lists the exit codes and the outcomes. For the request and the reply between the bug finder and the runner, and for how each result file is read, see [Page test request](contracts.md#page-test-request), [Runner reply](contracts.md#runner-reply), and [Result files](contracts.md#result-files).

`container_entry.py` writes `result.json` with the matching exit code. `docker_runner.py` accepts the outcome only when `result.json` matches the process exit code; any mismatch, crash, or timeout becomes `env_error`. Trace stop and browser close calls are wrapped in `try/except` so cleanup errors cannot mask the primary result.

| Exit Code | `ReproOutcome` | Meaning |
| --- | --- | --- |
| `0` | `passed` | Every step and check passed |
| `1` | `assertion_failed` | A check on the page failed |
| `2` | `script_error` | Any other error in `repro.py`, such as a click that timed out or two elements with one name |
| `3` | `env_error` | Launch failure, timeout, runner refusal, or missing/mismatched `result.json` |
| `4` | `boundary_blocked` | Reserved. `container_entry.py` never returns it today |

The exit code is not the final outcome. After the test, `src/orchestrator/reproduce.py` and `failure_sorting.py` correct it:

- A failure before the first planned step, such as a page that never opens, becomes `env_error`.
- A planned step that ended with exit code `2` becomes `assertion_failed`, because a click that cannot happen is a failed step too. Two elements with one name stay `script_error`, because the plan is wrong.
- A failure that the page blames on a missing setting or an outside service becomes `boundary_blocked`.

## 5. Pipeline Integration

- **Stage 2 (`src/orchestrator/reproduce.py`, `src/orchestrator/page_steps.py`):** The model outputs a structured `PagePlan` of steps rather than raw Playwright code. Our code validates names against `feature_map.md`, compiles each way in to a `ValidatedScript`, and runs it in the sandbox.
- **Deterministic gating (`src/orchestrator/gates.py`):** `Stage2Result` treats only `assertion_failed` outcomes paired with a matching code-bug diagnosis and confirmed quoted code lines as eligible to proceed past Stage 2. [Gate result](contracts.md#gate-result) describes how the decision is held.
