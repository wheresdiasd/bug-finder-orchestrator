# VPS Container Sandbox Technical Design

This document defines how the Bug Finder Orchestrator connects LLM providers (`google_genai` and `anthropic` by default in `config/models.env` for `./bf` container runs; OpenAI by default on host/non-`./bf` runs) to disposable Playwright Docker containers on the Hostinger KVM 4 VPS (`srv2261724.hstgr.cloud`), isolating untrusted browser test execution from host secrets and services.

## 1. Overview and Trust Boundaries

Model providers never connect to the VPS or to any sandbox container. All model calls are outbound HTTPS requests initiated by the orchestrator process on the VPS host (or the `bug-finder` container under `./bf`).

The orchestrator acts as the trusted bridge between two untrusted or stateless boundaries:

- **Model Provider APIs (stateless LLMs):** Receive prompts, guilty files, and sanitized artifacts over HTTPS; return structured JSON (`PagePlan`, `DiagnosticReport`, `CodeCause`).
- **VPS Host (trusted control plane):** Holds `.env` (provider API keys, `chmod 600`), runs Python + `deepagents`, stages per-run directories under `/tmp/runs/<run_id>/`, and launches containers.
- **Per-Run Docker Network (disposable execution plane):** Runs one throwaway Playwright container per attempt against either a staging URL or an isolated target app container on a per-run Docker bridge network.

```mermaid
flowchart LR
  subgraph CLOUD["Model Provider APIs (Stateless LLMs)"]
    LLM["Multi-provider LLMs (config/models.env: google_genai + anthropic; host default: openai)"]
  end

  subgraph VPS["Hostinger KVM 4 VPS (srv2261724.hstgr.cloud)"]
    subgraph HOST["Trusted Control Plane (VPS Host)"]
      ENV[".env (provider API keys, chmod 600)"]
      ORCH["Orchestrator (Python + Deep Agents)"]
      RUNDIR["Per-Run Dir (/tmp/runs/run_id/attempt_N/)"]
    end

    subgraph NET["Isolated Per-Run Docker Network"]
      BOX["Disposable Playwright Container (docker run --rm, non-root, no secrets)"]
      APP["Target App Container or Staging URL"]
    end
  end

  ENV -. "read by host only" .-> ORCH
  ORCH <-->|"Outbound HTTPS (prompts, code, results)"| LLM
  ORCH -->|"1. write repro.py"| RUNDIR
  ORCH -->|"2. docker run --rm -v attempt_N"| BOX
  BOX -->|"3. run Playwright repro.py"| APP
  BOX -->|"4. save screenshot, logs, trace"| RUNDIR
  RUNDIR -->|"5. read ReproProof + artifacts"| ORCH
```

## 2. Secret and Network Isolation Rules

1. **No host execution of generated scripts:** Never run LLM-generated `repro.py` directly on the Mac or VPS host. Containerized execution is mandatory.
2. **Host-only secrets:** `.env` stays on the VPS host (`chmod 600`) for the orchestrator process only. Never mount `.env`, `.git`, SSH keys, or pass model provider API keys into a Playwright container.
3. **Never use `--network=host`:** Passing `--network=host` exposes VPS-local services (Redis, Postgres, FastAPI receivers, metadata endpoints) to untrusted code. Connect containers only to a staging URL or a dedicated per-run Docker bridge network shared with the target app container. When no network is chosen (`PLAYWRIGHT_DOCKER_NETWORK` outside `./bf`), the container gets none.
4. **Concurrency cap:** `./bf` runs up to `BF_COPIES:-5` website copies and concurrent browser tests (`compose.yaml`); lower `BF_COPIES` on hosts with less than 16 GB RAM.

## 3. Per-Run Container Specification

Each reproduction attempt launches a fresh container from `docker/playwright-sandbox/Dockerfile` (`mcr.microsoft.com/playwright/python`), runs one script, and removes itself immediately.

| Setting | Value / Flag | Purpose |
| --- | --- | --- |
| Base image | `mcr.microsoft.com/playwright/python` | Matches Python 3.12 + Chromium binaries across Mac and VPS |
| Lifecycle | `--rm` | Destroys container state automatically on exit |
| Root filesystem | `--read-only` + `--tmpfs /tmp` | Prevents persistent writes inside the container outside mounted artifacts |
| Privileges | `--cap-drop=ALL` + `--user` (host `uid:gid`, `pwuser` fallback per `src/sandbox/launch.py:20-21`) | Drops Linux capabilities, avoids running as root, and matches host file ownership |
| Resource limits | `--memory=2g --cpus=1` | Prevents runaway browser or script loops from starving the VPS |
| Timeouts | `DEFAULT_IDLE_TIMEOUT_SECONDS = 30` / `DEFAULT_MAX_TIMEOUT_SECONDS = 300` (`src/sandbox/launch.py:13-14`) | Resets inactivity timer on `.heartbeat` polling (`0.5s`); kills hung containers and maps to `env_error` |
| Mounted workspace | `/tmp/runs/<run_id>/attempt_N/` only | Provides read access to `repro.py` and writable `artifacts/` output |

### Per-Attempt Directory Layout

Each retry writes to its own directory so an earlier failure screenshot never leaks into a later passing attempt:

```text
/tmp/runs/<run_id>/
  attempt_1/
    repro.py
    artifacts/
      .heartbeat
      console.json
      network_errors.json
      error.txt          # written when execution records an error
      failure.png        # only if assertion_failed or script_error
      page_evidence.json # structured DOM/a11y/network snapshot on failure
      result.json        # exit_code, failing_line, failing_statement
      trace.zip
  attempt_2/
    repro.py
    artifacts/
      ...
```

## 4. Exit Code and Typed Proof Contract

Inside the container, `src/sandbox/container_entry.py` wraps `repro.py` execution, captures browser telemetry, and maps every outcome to a strict process exit code (`src/sandbox/container_entry.py:20`, `src/sandbox/results.py:25`). The host wrapper (`src/sandbox/docker_runner.py`) parses that exit code and artifacts into a validated Pydantic `ReproProof`.

| Exit Code | `ReproOutcome` | Meaning | Retry in Step B? |
| --- | --- | --- | --- |
| `0` | `passed` | Generated script and all `expect(...)` checks passed (bug did not reproduce) | No |
| `1` | `assertion_failed` | Script ran cleanly and failed on a Playwright assertion (bug reproduced) | No |
| `2` | `script_error` | Bad selector, syntax error, missing import, or script error in `repro.py` | Yes (plan corrected once if ambiguous) |
| `3` | `env_error` | Browser failed to launch, target URL unreachable, container crash, or timeout (`30s` idle / `300s` max) | No (escalate cleanly) |
| `4` | `boundary_blocked` | Third-party or environment boundary blocked reproduction (`EXIT_BOUNDARY_BLOCKED` in `src/sandbox/container_entry.py:20`, `ReproOutcome.BOUNDARY_BLOCKED` in `src/sandbox/results.py:25`) | No (escalate as `setup_problem`) |

### Telemetry and Artifact Safety

- Wrap `page.screenshot(...)` and `context.tracing.stop(...)` inside `try/except` in `container_entry.py` so a crashed page or closed context cannot mask the primary exception or corrupt the exit code.
- Never default missing or crashed outcomes to `assertion_failed`; any runner, container, or launch failure must surface as `env_error`.

## 5. Stage 2 and Stage 4 Integration Rules

### Stage 2: Declarative `PagePlan` Rendered by `page_steps.py`

- **Models never write Playwright code directly:** Stage 2 returns a validated `PagePlan` (`src/orchestrator/stage2_schemas.py`) referencing only element names from `feature_map.md`.
- **Deterministic rendering:** `src/orchestrator/page_steps.py` validates every step against `feature_map.md` and compiles each way in into a `ValidatedScript` executed inside the disposable container.
- **Deterministic gates (`Stage2Result`):** `src/orchestrator/gates.py` computes `bug_proven`, `stop_reason`, `proceed_to_stage3`, and `status` directly from sandbox `ReproProof` outcomes, `DiagnosticReport`, and verified `CodeCause` quotes—no model output can override a gate.

### Stage 4: Write Isolation for Fix Verification

- `deepagents` `FilesystemBackend(root_dir=..., virtual_mode=True)` prevents path traversal outside `root_dir`, but reads and writes directly on disk without copying files.
- Before enabling `read_only=False` in Stage 4, isolate edits inside a detached `git worktree` (with `shutil.copytree` fallback for non-git fixtures) or inside a disposable container workspace.
- Verify fixes by replaying Stage 2's saved `repro.py` inside a fresh container and confirming `assertion_failed` flips to `passed` (`FAIL -> PASS`).

## 6. VPS-First Development and Execution Workflow

Heavy workloads (Docker builds, Playwright containers, `pytest` runs, and target applications such as `targets/oneup-landing`) execute directly on `srv2261724.hstgr.cloud` over SSH (`ControlMaster` multiplexed session), keeping the local Mac free of heavy Chromium and Docker processes.
