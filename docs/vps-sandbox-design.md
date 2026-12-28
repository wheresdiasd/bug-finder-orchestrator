# VPS Container Sandbox Technical Design

This document defines how the Bug Finder Orchestrator connects OpenAI models to disposable Playwright Docker containers on the Hostinger KVM 4 VPS (`srv2261724.hstgr.cloud`), isolating untrusted model-generated browser tests from host secrets and services.

## 1. Overview and Trust Boundaries

OpenAI never connects to the VPS or to any sandbox container. All model calls are outbound HTTPS requests initiated by the orchestrator process on the VPS host.

The orchestrator acts as the trusted bridge between two untrusted or stateless boundaries:

- **OpenAI Cloud (stateless LLM):** Receives prompts, guilty files, and sanitized artifacts over HTTPS; returns structured JSON or Playwright `repro.py` text.
- **VPS Host (trusted control plane):** Holds the certificate that signs the bug finder in to Google, and no key file. Runs Python + `deepagents`, stages per-run directories under `/tmp/runs/<run_id>/`, and launches containers.
- **Per-Run Docker Network (disposable execution plane):** Runs one throwaway Playwright container per attempt against either a staging URL or an isolated target app container on a per-run Docker bridge network.

```mermaid
flowchart LR
  subgraph CLOUD["OpenAI Cloud (Stateless LLM)"]
    LLM["OpenAI API (gpt-6-luna / gpt-6.1-terra)"]
  end

  subgraph VPS["Hostinger KVM 4 VPS (srv2261724.hstgr.cloud)"]
    subgraph HOST["Trusted Control Plane (VPS Host)"]
      ENV["Certificate for Google Secret Manager"]
      ORCH["Orchestrator (Python + Deep Agents)"]
      RUNDIR["Per-Run Dir (/tmp/runs/run_id/attempt_N/)"]
    end

    subgraph NET["Isolated Per-Run Docker Network"]
      BOX["Disposable Playwright Container (docker run --rm, non-root, no secrets)"]
      APP["Target App Container or Staging URL"]
    end
  end

  ENV -. "read by the orchestrator only" .-> ORCH
  ORCH <-->|"Outbound HTTPS (prompts, code, results)"| LLM
  ORCH -->|"1. write repro.py"| RUNDIR
  ORCH -->|"2. docker run --rm -v attempt_N"| BOX
  BOX -->|"3. run Playwright repro.py"| APP
  BOX -->|"4. save screenshot, logs, trace"| RUNDIR
  RUNDIR -->|"5. read ReproProof + artifacts"| ORCH
```

## 2. Secret and Network Isolation Rules

1. **No host execution of generated scripts:** Never run LLM-generated `repro.py` directly on the Mac or VPS host. Containerized execution is mandatory.
2. **Keys only in the orchestrator:** It reads its keys from Google when it starts and keeps them in memory. Never mount the certificate folder, `.env`, `.git` or SSH keys into a Playwright container, and never pass a model key to one.
3. **Never use `--network=host`:** Passing `--network=host` exposes VPS-local services (Redis, Postgres, FastAPI receivers, metadata endpoints) to untrusted code. Connect containers only to a staging URL or a dedicated per-run Docker bridge network shared with the target app container. When no network is chosen (`PLAYWRIGHT_DOCKER_NETWORK` outside `./bf`), the container gets none.
4. **No VPS concurrency cap for now:** Worker concurrency stays uncapped while validating the single-run and end-to-end Stages 1 to 4 pipeline; revisit container limits when adding webhook queues.

## 3. Per-Run Container Specification

Each reproduction attempt launches a fresh container from `docker/playwright-sandbox/Dockerfile` (`mcr.microsoft.com/playwright/python`), runs one script, and removes itself immediately.

| Setting | Value / Flag | Purpose |
| --- | --- | --- |
| Base image | `mcr.microsoft.com/playwright/python` | Matches Python 3.12 + Chromium binaries across Mac and VPS |
| Lifecycle | `--rm` | Destroys container state automatically on exit |
| Root filesystem | `--read-only` + `--tmpfs /tmp` | Prevents persistent writes inside the container outside mounted artifacts |
| Privileges | `--cap-drop=ALL` + `--user pwuser` | Drops Linux capabilities and avoids running as root |
| Resource limits | `--memory=2g --cpus=1` | Prevents runaway browser or script loops from starving the VPS |
| Hard timeout | 60 seconds host-enforced timeout | Kills hung Playwright processes cleanly and maps to `env_error` |
| Mounted workspace | `/tmp/runs/<run_id>/attempt_N/` only | Provides read access to `repro.py` and writable `artifacts/` output |

### Per-Attempt Directory Layout

Each retry writes to its own directory so an earlier failure screenshot never leaks into a later passing attempt:

```text
/tmp/runs/<run_id>/
  attempt_1/
    repro.py
    artifacts/
      console.json
      network_errors.json
      failure.png        # only if assertion_failed or script_error
      trace.zip
  attempt_2/
    repro.py
    artifacts/
      ...
```

## 4. Exit Code and Typed Proof Contract

Inside the container, `src/sandbox/container_entry.py` wraps `repro.py` execution, captures browser telemetry, and maps every outcome to a strict process exit code. The host wrapper (`src/sandbox/docker_runner.py`) parses that exit code and artifacts into a validated Pydantic `ReproProof`.

| Exit Code | `ReproOutcome` | Meaning | Retry in Step B? |
| --- | --- | --- | --- |
| `0` | `passed` | Generated script and all `expect(...)` checks passed (bug did not reproduce) | No |
| `1` | `assertion_failed` | Script ran cleanly and failed on a Playwright assertion (bug reproduced) | No |
| `2` | `script_error` | Bad selector, syntax error, missing import, or script error in `repro.py` | Yes (up to `max_retries`) |
| `3` | `env_error` | Browser failed to launch, target URL unreachable, container crash, or 60s timeout | No (escalate cleanly) |

### Telemetry and Artifact Safety

- Wrap `page.screenshot(...)` and `context.tracing.stop(...)` inside `try/except` in `container_entry.py` so a crashed page or closed context cannot mask the primary exception or corrupt the exit code.
- Never default missing or crashed outcomes to `assertion_failed`; any runner, container, or launch failure must surface as `env_error`.

## 5. Stage 2 and Stage 4 Integration Rules

### Stage 2: Generated Scripts Replace `STEP_HANDLERS`

- **Delete `STEP_HANDLERS`:** Remove the custom 9-action `STEP_HANDLERS` dispatcher and `ReproPlan`/`ReproStep` schemas once `docker_runner.py` is wired.
- **Generate real Playwright code:** Step B (`src/orchestrator/stage2_prompts.py` + `src/orchestrator/repro_exec.py`) generates a self-contained Playwright `repro.py` using web-first `expect(...)` assertions and strict locators (`get_by_role`, `get_by_test_id`, or single-match locators without blind `.first` masking or fixed `wait_ms` sleeps).
- **Deterministic Gate 2B:** In `src/orchestrator/classify.py`, enforce deterministically that if `proof.outcome != ReproOutcome.ASSERTION_FAILED`, `reproduced` and `proceed_to_stage3` are always `False` regardless of LLM output.

### Stage 4: Write Isolation for Fix Verification

- `deepagents` `FilesystemBackend(root_dir=..., virtual_mode=True)` prevents path traversal outside `root_dir`, but reads and writes directly on disk without copying files.
- Before enabling `read_only=False` in Stage 4, isolate edits inside a detached `git worktree` (with `shutil.copytree` fallback for non-git fixtures) or inside a disposable container workspace.
- Verify fixes by replaying Stage 2's saved `repro.py` inside a fresh container and confirming `assertion_failed` flips to `passed` (`FAIL -> PASS`).

## 6. VPS-First Development and Execution Workflow

Heavy workloads (Docker builds, Playwright containers, `pytest` runs, and target applications such as `targets/oneup-landing`) execute directly on `srv2261724.hstgr.cloud` over SSH (`ControlMaster` multiplexed session), keeping the local Mac free of heavy Chromium and Docker processes.
