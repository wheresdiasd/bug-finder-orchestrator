# Process, Log, and Resource Monitoring Benchmark

- **Ticket:** [ONE-9 — Observability: benchmark and implement lightweight process, log, and resource monitoring](https://linear.app/one-up-tech/issue/ONE-9/observability-benchmark-and-implement-lightweight-process-log-and)
- **Scale-up context:** Early-stage, `$0` or near-`$0` budget, minimal ops burden on a single Linux VPS (`4 vCPU`, `15 GiB RAM`, `193 GB NVMe SSD`).
- **Status:** Research benchmark only. Final stack selection remains open for Diego to decide.

---

## 1. Scope & Boundaries

**What this document *is* responsible for:**
- Comparing primary-source facts (license, resource footprint, capabilities, free-tier hard limits, ops burden) across:
  1. Python process logging & resource instrumentation libraries.
  2. Lightweight self-hosted OSS VPS/Docker/process monitors.
  3. Managed free-tier observability platforms and LangSmith OpenTelemetry (OTel) compatibility.
- Documenting failure modes specific to ephemeral `docker run --rm` Playwright sandboxes (~5–30s lifespan, ~40 MB `trace.zip` artifacts per run).
- Explaining how to correlate process/container telemetry with existing LangSmith traces.
- Presenting three candidate stack options with candid trade-offs and failure modes.

**What this document *does not* cover:**
- Installing packages, modifying orchestrator code, launching Docker containers, or changing `.env`.
- Selecting a final tool stack unilaterally (all architectural choices belong to Diego).
- LLM prompt evaluation, dataset curation, or behavioral evals (tracked separately from infra/process monitoring).
- Multi-node Kubernetes observability or paid enterprise pricing beyond noting hard free-tier boundaries (deferred to `ONE-7`).

---

## 2. Current Gaps & VPS Hardware Constraints

### Host & Workload Profile
- **VPS capacity (reported):** `4 vCPU`, `15 GiB RAM`, `193 GB NVMe SSD` *(note: [tech-stack.md](file:///home/dev/bug-finder-orchestrator/docs/tech-stack.md#L85) lists Hostinger KVM 4 nominal marketing specs as `4 vCPU, 16 GB RAM, 200 GB NVMe`, which corresponds to ~`15 GiB / 193 GB` usable decimal vs. binary sizing)*.
- **Sandbox workload:** Disposable `docker run --rm` Playwright + Chromium containers (~5–30s typical lifespan), each capped at `--memory=2g --cpus=1`, `--read-only`, `--tmpfs /tmp:rw,noexec,nosuid,size=512m`, `--cap-drop=ALL`, and non-root user.
- **Artifact volume:** Each attempt writes `repro.py` and `artifacts/` (`console.json`, `network_errors.json`, optional `failure.png`, `trace.zip` at ~40 MB).

### Concrete Gaps Found in Current Code
1. **Minimal, optional event logging:** [event_logger.py](file:///home/dev/bug-finder-orchestrator/src/orchestrator/event_logger.py#L12-L37) appends JSONL lines (`ts`, `run_id`, `stage`, `event`, `payload`) only when `--log-file` is passed to [cli.py](file:///home/dev/bug-finder-orchestrator/src/orchestrator/cli.py#L24). There is no log rotation, no structured `stderr` sink, no cross-process file lock, and no process/container CPU, RAM, or disk telemetry.
2. **OOM kills and signals are indistinguishable from generic errors:** [docker_runner.py](file:///home/dev/bug-finder-orchestrator/src/sandbox/docker_runner.py#L200-L205) maps any exit code not matching the container's `result.json` sentinel (or outside `{0, 1, 2, 3}`) directly to `ReproOutcome.ENV_ERROR`. Exit code `137` (`SIGKILL` / possible OOM) is never tagged as `oom_killed`, and `--rm` deletes the container before post-exit `docker inspect` can run.
3. **No duration, peak memory, or container metadata on `ReproProof`:** [docker_runner.py](file:///home/dev/bug-finder-orchestrator/src/sandbox/docker_runner.py#L172) generates `container_name = f"bf-sandbox-{uuid.uuid4().hex[:8]}"`, but does not attach `run_id` labels, does not capture wall-clock duration, and does not capture container memory/OOM stats.
4. **No link between JSONL events and LangSmith traces:** [cli.py](file:///home/dev/bug-finder-orchestrator/src/orchestrator/cli.py#L31) and [docker_runner.py](file:///home/dev/bug-finder-orchestrator/src/sandbox/docker_runner.py#L150) decorate functions with `@traceable`, while [state.py](file:///home/dev/bug-finder-orchestrator/src/orchestrator/state.py#L27) creates an independent 12-char hex `run_id`. LangSmith's `trace_id`, `run.id`, and trace URL (`get_url()`) are not recorded in `EventLogger` or `ReproProof`.
5. **Unbounded artifact growth & uncapped concurrency:** [repro_exec.py](file:///home/dev/bug-finder-orchestrator/src/orchestrator/repro_exec.py#L66) allows up to `max_retries + 2` range = **3 attempts** per run (`attempt_1`..`attempt_3`) with no pruning policy. At ~40 MB per `trace.zip`, 1,000 attempts consume ~40 GB (up to ~120 MB per retried run). Concurrency is currently uncapped ([vps-sandbox-design.md](file:///home/dev/bug-finder-orchestrator/docs/vps-sandbox-design.md#L48)); with `--memory=2g` per container, **~7 simultaneous Playwright containers** can exhaust host RAM (`14 GiB / 15 GiB`) before accounting for OS, target app, Docker, or orchestrator RAM.
6. **Doc-to-code timeout drift:** [vps-sandbox-design.md](file:///home/dev/bug-finder-orchestrator/docs/vps-sandbox-design.md#L61) specifies a 60s hard timeout, whereas [docker_runner.py](file:///home/dev/bug-finder-orchestrator/src/sandbox/docker_runner.py#L18-L19) sets `DEFAULT_IDLE_TIMEOUT_SECONDS = 30` and `DEFAULT_MAX_TIMEOUT_SECONDS = 300`.
7. **Inside-container tracing overhead & error safety:** [container_entry.py](file:///home/dev/bug-finder-orchestrator/src/sandbox/container_entry.py#L93) starts Playwright tracing with `screenshots=True, snapshots=True, sources=True` on every attempt (driving the ~40 MB `trace.zip` size). If the container is killed by `SIGKILL` (OOM or timeout), `finally:` never runs, so neither `trace.zip` nor `result.json` is written.

---

## 3. Primary-Source Comparison Matrices

### Matrix A: Python Process Logging & Resource Instrumentation Libraries

| Library | License | Overhead / Footprint | JSON / Async & Thread Safety | Covers (Process Logs / Process Mem & CPU / Cgroup / Traces) | Cost / Maintenance | LangSmith `run_id` Correlation | Primary Sources |
| --- | --- | --- | --- | --- | --- | --- | --- |
| **stdlib `logging`** (+ `QueueHandler` / `QueueListener`) | PSF License (built into Python) | Lowest (zero extra deps). Use `QueueHandler` to offload I/O from hot threads. | Manual JSON `Formatter` (or small helper). Thread-safe within one process via internal locks; **not** multi-process safe to the same file. | Process logs only. No resource metrics. | `$0`; Python core stdlib. | Pass `extra={"run_id": ..., "langsmith_trace_id": ..., "langsmith_url": ...}` or filter. | [Python `logging` docs](https://docs.python.org/3/library/logging.html), [`logging.handlers`](https://docs.python.org/3/library/logging.handlers.html) |
| **`structlog`** | Dual: **MIT** or **Apache-2.0** | Very low; optional `orjson` serializer speeds up `JSONRenderer`. | Native processor pipeline with `JSONRenderer`; bridges stdlib `logging` via `ProcessorFormatter`. Contextvars support for async/thread context. | Process logs only. No resource metrics. | `$0`; actively maintained. | Built-in `contextvars.bind_contextvars(run_id=..., langsmith_trace_id=..., langsmith_url=...)` attaches IDs to every log line automatically. | [`hynek/structlog`](https://github.com/hynek/structlog) |
| **`loguru`** | **MIT** | Low (slight overhead from rich record dict + formatting). | `serialize=True` emits JSON (verbose nested `record` object unless custom sink is written). Thread-safe and multiprocess-safe via `enqueue=True` (uses queue). | Process logs only. No resource metrics. | `$0`; actively maintained. | `logger.bind(run_id=..., langsmith_trace_id=...)` or `contextualize(...)`. | [`Delgan/loguru`](https://github.com/Delgan/loguru) |
| **`psutil`** | **BSD-3-Clause** | Minimal (C extensions reading `/proc` and OS APIs directly); zero background daemon. | Synchronous point-in-time calls (`Process.memory_info()` -> RSS/VMS, `cpu_percent(interval=None)`). Thread-safe read-only calls; callers own sampling cadence. | **Host & process** CPU, RAM (RSS/VMS), disk usage, open FDs, child processes. **Does not** natively enforce or report container cgroup v2 limits/peaks (must read `/sys/fs/cgroup/` directly on Linux). | `$0`; actively maintained. | Caller emits `psutil` snapshots inside `structlog`/JSONL records tagged with `run_id`. | [`giampaolo/psutil`](https://github.com/giampaolo/psutil), [psutil docs](https://psutil.readthedocs.io/) |
| **OpenTelemetry Python SDK** (`opentelemetry-sdk`) | **Apache-2.0** | Higher than pure logging (span objects, context propagation, `BatchSpanProcessor` background thread, protobuf/HTTP export). Use sampling/batching to limit overhead. | Native trace/span propagation and metrics SDK (**Stable**). Logs API/SDK (`opentelemetry.sdk._logs`) is still maturing/under underscore-prefixed modules. | Traces & metrics (stable), logs (maturing). Needs exporters + backend to store/view data; does not replace host/container OOM monitoring by itself. | `$0`; CNCF project, active releases. | Strongest future fit: injects `trace_id`/`span_id` into logs and can fan out spans via OTel Collector to LangSmith + another backend. | [`open-telemetry/opentelemetry-python`](https://github.com/open-telemetry/opentelemetry-python), [OTel Python docs](https://opentelemetry.io/docs/languages/python/) |

---

### Matrix B: Lightweight Self-Hosted OSS Monitors (Docker / VPS)

*Covers key: `PyLogs` = Python process JSONL/app logs · `LiveDocker` = live Docker stdout/stderr tail · `Mem/CPU` = host + container memory/CPU · `Disk/OOM` = host disk usage & OOM visibility · `Alert` = built-in threshold/event alerting.*

| Tool / Stack | License | Typical RAM / CPU Footprint | PyLogs | LiveDocker | Mem/CPU | Disk/OOM | Alert | Cost & Deployment Ops | Ephemeral `--rm` Caveat | LangSmith `run_id` Correlation | Primary Sources |
| --- | --- | --- | :---: | :---: | :---: | :---: | :---: | --- | --- | --- | --- |
| **Beszel** (Hub + Agent) | **MIT** | Very low: **~10–50 MB RAM** hub + **~8–25 MB RAM** agent (PocketBase/SQLite, Go). | No | Partial (per-container detail UI; not centralized log search) | Yes (host + Docker/Podman) | Yes (disk, CPU, mem, status) | Yes (thresholds -> Discord/Telegram/SMTP/webhooks via Shoutrrr) | `$0`; 2 tiny containers, minimal ops. Mounts `/var/run/docker.sock:ro`. | **Misses short runs:** default polling interval is fixed at **60s** — a 5–30s `--rm` container often starts and exits between polls. | None natively. | [`henrygd/beszel`](https://github.com/henrygd/beszel), [beszel.dev](https://beszel.dev/) |
| **Dozzle** | **MIT** | Very low: **~15 MB RAM**, minimal CPU (Go + Vue; stateless, no disk index). | No (unless redirected to container stdout) | **Yes** (SSE/WebSocket live tail, regex, JSON highlighting) | Live charts only (no long-term TSDB) | No host disk history; **Docker event alerts** include OOM/unhealthy | Yes (log regex, CPU/mem, & Docker lifecycle events -> Slack/Discord/ntfy/webhook) | `$0`; 1 container + optional `/data` volume for alert config. Mounts `/var/run/docker.sock`. | Streams live while container runs; **no historical log retention** after `--rm` exits (stateless by design). | Searchable live if JSON logs include `run_id`; no persistent lookup post-exit. | [`amir20/dozzle`](https://github.com/amir20/dozzle), [dozzle.dev](https://dozzle.dev/) |
| **Netdata** (single-node Agent) | **GPL-3.0+** (Agent core) | Moderate: **~200–350 MB RAM**, `<5%` of 1 CPU core with default 1s collection + ML + 3-tier DB (slim edge mode ~30 MiB with features disabled). | Partial (systemd-journal & weblog plugins, not arbitrary JSONL files) | No centralized Docker log UI | **Yes (1s granularity)** — host, processes, cgroups, Docker auto-discovery | Yes (disk, cgroup memory, ML anomaly detection) | Yes (1,100+ stock alerts -> Email/Slack/Telegram/Discord/PagerDuty) | `$0` self-hosted Agent; 1 container (needs `--pid=host`, `--network=host`, `SYS_PTRACE`, `/var/run/docker.sock:ro`). Cloud UI adds separate terms. | Best 1s resolution among OSS agents, **but** containers living <1s or exiting before scrape/flush can still vanish; cgroup events still better captured at launcher. | None natively for LLM traces. | [`netdata/netdata`](https://github.com/netdata/netdata), [Netdata docs](https://learn.netdata.cloud/) |
| **VictoriaMetrics + VictoriaLogs** (single-node) | **Apache-2.0** (both) | Low-to-moderate: docs do not publish a single fixed idle MB number; VictoriaMetrics defaults to up to **60% of system RAM** for cache unless capped via `-memory.allowedPercent` (e.g., `10–20%`). VictoriaLogs advertises far lower RAM/disk than Elasticsearch/Loki. | **Yes** (if shipped via Vector/Fluent Bit/Alloy/HTTP) | Only with a log shipper | Yes (with exporter/collector like `vmagent` / `node_exporter` / cAdvisor) | Yes (via exporters + `vmalert`) | Yes (via separate `vmalert` + Alertmanager) | `$0`; low backend ops (single binary each), **but** needs collectors + shipper + alerting + Grafana/LogsUI to form a complete stack. | Collectors still lose `--rm` logs unless streamed in real time or captured by the host launcher. Metrics still depend on scrape interval. | **Yes** (high-cardinality `run_id` fields are indexed/searchable cleanly in VictoriaLogs via LogsQL). | [VictoriaMetrics docs](https://docs.victoriametrics.com/), [VictoriaLogs repo](https://github.com/VictoriaMetrics/VictoriaLogs) |
| **Prometheus + Loki + cAdvisor + Grafana** (+ Alloy; *note: Promtail EOL Mar 2026*) | **Apache-2.0** (Prometheus, cAdvisor, Alloy); **AGPL-3.0** (Loki, Grafana) | **Heavy for 15 GiB shared VPS:** ~500 MB–1.5+ GB RAM combined baseline (Prometheus ~200 MB–1 GB+, cAdvisor ~50–150 MB, Grafana ~100–200 MB, Loki/Alloy ~100–300 MB; Loki single-binary can OOM under broad queries). | Yes (via Alloy) | Yes (via Alloy -> Loki) | Yes (cAdvisor reads cgroups; `housekeeping_interval=1s` default, Prometheus global default `scrape_interval=1m`, commonly set to `15s`) | Yes (with Alertmanager/Grafana Alerting + `node_exporter`) | Yes (Alertmanager / Grafana Alerting) | `$0`; **high ops burden** (4–6 containers, YAML configs, label cardinality tuning, retention, AGPL considerations if offering as SaaS). | **Classic failure case:** `15s–60s` scrapes miss 5–30s containers; high container churn inflates TSDB series cardinality; `--rm` deletes log files before tailers read them. | Possible via `run_id` as structured metadata/field (never as a Prometheus label — causes cardinality explosion). | [`prometheus/prometheus`](https://github.com/prometheus/prometheus), [`google/cadvisor`](https://github.com/google/cadvisor), [`grafana/loki`](https://github.com/grafana/loki), [`grafana/grafana`](https://github.com/grafana/grafana), [`grafana/alloy`](https://github.com/grafana/alloy) |
| **Glances** (`glances -w`) | **LGPL-3.0** | Low: **~50–150 MB RAM** (Python + `psutil` + FastAPI web server). | No | No | Yes (live host, process, Docker/Podman stats) | Live thresholds & color alerts (no persistent log/event DB by default) | Basic (threshold colors, log entries, action scripts; no rich notification router) | `$0`; 1 container (or pip). Container mode needs `--pid=host`, `--network=host`, `/var/run/docker.sock:ro`. | Live snapshot tool; misses short-lived `--rm` runs once exited. REST API polls on demand. | None. | [`nicolargo/glances`](https://github.com/nicolargo/glances), [Glances docs](https://glances.readthedocs.io/) |
| **SigNoz** (self-hosted Docker Standalone) | **MIT** core (`ee/` & `cmd/enterprise/` under commercial license) | **Very heavy for this VPS:** Official minimum **4 GB RAM** allocated to Docker (practical sizing 8–16 GB+ with ClickHouse + OTel Collector); 2–4 vCPU recommended. | Yes (via OTel) | Yes (via OTel) | Yes (host/container metrics via OTel Collector) | Yes (via ClickHouse metrics/logs) | Yes (built-in alerting) | `$0` OSS; **high ops & resource cost** (ClickHouse + multi-container stack consumes 25–50%+ of our 15 GiB VPS RAM before Playwright even runs). | OTel push avoids scrape misses **for orchestrator spans**, but container OOM/exit telemetry still needs launcher/event hook. | Native if exporting OTel spans to both SigNoz and LangSmith via Collector fan-out. | [`SigNoz/signoz`](https://github.com/SigNoz/signoz), [SigNoz Docker docs](https://signoz.io/docs/install/self-hosted/docker-standalone/) |

---

### Matrix C: Managed Free-Tier Options & LangSmith OpenTelemetry Compatibility

| Service | Free Tier Cost & Hard Limits | Retention | Users / Alerting | VPS Overhead | Covers (Logs / Metrics / Traces / Errors) | LangSmith OTel / `run_id` Correlation | Primary Sources |
| --- | --- | --- | --- | --- | --- | --- | --- |
| **Grafana Cloud Free** | **`$0` forever** (hard-capped, no credit card, data dropped over cap): **10,000 active metric series**, **50 GB logs/mo**, **50 GB traces/mo**, **50 GB profiles/mo**, 50k RUM sessions, 500 k6 VUh, 100k API + 10k browser synthetics. | **14 days** | **3 active users**; Grafana Alerting included | Tiny shipper only (Grafana Alloy or OTel HTTP push from Python) | Logs (Loki), Metrics (Prometheus/OTLP), Traces (Tempo), Profiles (Pyroscope) | Store `run_id`, `langsmith_trace_id`, `langsmith_url` in logs/trace attributes. Links back to LangSmith UI. | [Grafana Cloud pricing](https://grafana.com/pricing/) |
| **Better Stack (Free)** | **`$0` free tier:** **3 GB logs**, **3 GB traces**, **30 GB metrics** *(plus 100k exceptions/mo reported on directory listings — verify on checkout)*, **10 uptime monitors/heartbeats** (3-min interval), 1 status page. Paid responder starts at **$29/mo annual ($34/mo monthly)** + usage (`~$0.15/GB` ingest, `~$0.08/GB-mo` retention US). | **3 days** for logs & traces *(tight for debugging weekend/weekly regressions)* | Unlimited read-only team members; basic email & Slack alerts | Tiny (HTTP/OTLP push or Vector/Fluent Bit) | Logs, Traces, Metrics, Uptime/Heartbeats | Searchable JSON fields (`run_id`, `langsmith_url`). | [Better Stack pricing](https://betterstack.com/pricing) |
| **Sentry (Developer Free)** | **`$0` forever** (no overages allowed; drops events past quota): **5,000 errors/mo**, **5M spans/mo**, **5 GB logs/mo**, **50 session replays/mo**, **1 GB attachments/mo**, 1 uptime monitor, 1 cron monitor. Paid Team starts ~$26–29/mo. | **30 days** | **1 user limit**; basic alerts, up to 10 custom dashboards | Tiny (`sentry-sdk` in Python) | Errors/exceptions (best-in-class), Spans, Logs, 1 cron/uptime monitor. **Not** a host disk/Docker resource monitor. | `sentry_sdk.set_tag("run_id", ...)`, `set_context("langsmith", {"trace_id": ..., "url": ...})`. | [Sentry pricing](https://sentry.io/pricing/) |
| **LangSmith (Developer Free + OTel)** | **`$0` forever:** **1 seat**, **5,000 base traces/mo**. Plus plan: **$39/seat/mo**, 10,000 base traces/mo + pay-as-you-go overages (LSUs / extended retention). | **14 days** (base traces) | **1 seat**; LLM trace UI & evaluators (not infra pager) | Minimal (already installed: `langsmith>=0.16.0`) | **Traces/spans only** via OTLP (`/otel/v1/traces` — US/EU/APAC). **Does NOT ingest `/v1/logs` or `/v1/metrics`** on the public agent endpoint. Supports custom/non-LLM spans (e.g., `tracer.start_as_current_span(...)`) and Collector fan-out alongside GenAI/OpenInference attributes. | Source of truth for agent traces. Expose `run.id`, `run.trace_id`, `run.get_url()` via `get_current_run_tree()`. | [LangChain pricing](https://www.langchain.com/pricing), [LangSmith OTel docs](https://docs.langchain.com/langsmith/trace-with-opentelemetry), [LangSmith `RunTree` / Python SDK docs](https://docs.langchain.com/langsmith/) |

> **Key LangSmith OTel takeaway:** LangSmith's public OTLP endpoint (`/otel/v1/traces`) is **traces-only** — it accepts custom non-LLM spans (so you can record a `docker_playwright_sandbox` span with exit code, `oom_killed`, `duration_ms`, and `peak_memory_bytes` attributes), but it **cannot** replace a log sink, host disk monitor, or container OOM/metrics alert pipeline.

---

## 4. Deep Dive: Ephemeral `--rm` Container Monitoring & LangSmith Correlation

### Why Naive Scrape-Based Monitors Fail on Playwright Sandboxes
```mermaid
sequenceDiagram
  participant O as Orchestrator (Python)
  participant D as Docker Daemon
  participant C as Playwright Container (--rm)
  participant M as Scrape Monitor (15s–60s poll)

  O->>D: docker run --rm --memory=2g --name bf-sandbox-xxxx
  D->>C: start (t=0s)
  Note over M: Polls at t=0s (before start)...
  C->>C: Chromium launches, hits 2 GiB cap at t=9s
  D-->>C: Kernel OOM killer sends SIGKILL (exit 137)
  D->>D: --rm deletes container + json-file logs at t=9.2s
  O->>O: Only sees returncode=137 (result.json missing)
  Note over M: Next poll at t=60s (Beszel) or t=15s (Prom): container gone!
```

1. **Scrape interval blindness:** Prometheus defaults to `scrape_interval: 1m` (commonly tuned to `15s`); Beszel polls Docker at a fixed `60s` interval; even cAdvisor caches stats only briefly in memory (`--storage_duration`, default ~1–2 min) while polling at `--housekeeping_interval=1s`. A 5–30s Playwright container routinely starts, spikes to 1.9 GiB, and dies **completely between two scrapes**.
2. **Container logs disappear with `--rm`:** With Docker's default `json-file` or `local` logging drivers, `--rm` deletes container metadata **and** local log files the instant the container exits. After exit, `docker logs` and `docker inspect` both fail (`No such container`). In our architecture, [docker_runner.py](file:///home/dev/bug-finder-orchestrator/src/sandbox/docker_runner.py#L122) already attaches `stdout=PIPE, stderr=PIPE` via `subprocess.Popen`, so capturing container stdout/stderr in the host launcher avoids losing them to `--rm`.
3. **Exit code `137` ≠ always OOM:** `137 = 128 + 9 (SIGKILL)`. It can mean:
   - True kernel cgroup OOM kill (`OOMKilled=true`), **or**
   - External `SIGKILL` (timeout escalation, `docker rm -f`, manual kill, host pressure).
   Because [docker_runner.py](file:///home/dev/bug-finder-orchestrator/src/sandbox/docker_runner.py#L105) itself calls `docker rm -f`, distinguishing true OOM from timeout/external kill **cannot** rely on `137` alone.
4. **How to actually detect OOM & peak RAM on `--rm` containers:**
   - **Option A — `docker events` listener (real-time push):** Run `docker events --filter type=container --filter event=oom --filter event=die --format '{{json .}}'` on the host (or via a lightweight daemon/thread) and label containers with `--label bug_finder.run_id=<run_id>`. Docker emits `oom` before `die`/`destroy` even when `--rm` is set.
   - **Option B — Linux cgroup v2 files (while container is alive):** Read the container's cgroup directory on the host before exit (or check `memory.peak` and `memory.events` counters: `max`, `oom`, `oom_kill`, `oom_group_kill`). Per kernel docs, `memory.peak` records peak bytes since cgroup creation, and `memory.events` counts every OOM kill in that cgroup.
   - **Option C — Keep container briefly until inspected:** Remove `--rm` inside `docker_runner.py`, run `docker inspect <name> --format '{{.State.ExitCode}} {{.State.OOMKilled}} {{.State.Error}}'` right after exit, then explicitly run `docker rm -f <name>` in a `finally:` block. *(Caveat: if the Python orchestrator crashes hard with `SIGKILL`, an exited container stays on disk until a reaper cleans up containers labeled `bug_finder.sandbox=true`.)*
   - **Host kernel corroboration:** `journalctl -k -e | grep -i oom` or `dmesg -T | grep -i oom` verifies whether the kernel killed a process inside a container cgroup vs. a host service.
5. **Disk growth math for ~40 MB `trace.zip` artifacts:**
   - 1 attempt with `screenshots=True, snapshots=True, sources=True` ≈ `40 MB`.
   - 1 retried run (up to 3 attempts in `repro_exec.py`) ≈ `120 MB`.
   - On a `193 GB` NVMe SSD (assuming ~40–60 GB reserved for OS, Docker images, target app builds, Postgres, and headroom), **~1,000–3,000 attempts** exhaust usable disk space if unpruned.
   - Simple mitigations (orthogonal to monitoring choice): monitor `/` free disk percentage (alert at 75% / 85%), delete `trace.zip` on `passed` runs after retention window, or disable `sources=True` / `screenshots=True` when not debugging.

### Correlating Process/Container Logs Back to LangSmith Traces
In `cli.py` and `docker_runner.py`, LangSmith creates a `RunTree` inside `@traceable`. Using `langsmith.run_helpers.get_current_run_tree()`:
- Read `run.id`, `run.trace_id`, and `run.get_url()` inside `_run_pipeline` and `run_in_docker` (only when tracing is enabled and `run is not None`).
- Stamp the same correlation envelope onto **every** layer:

```json
{
  "ts": "2026-12-21T16:36:48Z",
  "level": "info",
  "event": "sandbox_completed",
  "run_id": "a1b2c3d4e5f6",
  "attempt": 1,
  "container_name": "bf-sandbox-9f0a1b2c",
  "langsmith_trace_id": "019...",
  "langsmith_run_id": "019...",
  "langsmith_url": "https://smith.langchain.com/o/.../r/...",
  "duration_ms": 14210,
  "docker_exit_code": 137,
  "oom_killed": true,
  "peak_memory_mb": 2047.8,
  "orch_rss_mb": 142.3,
  "disk_free_gb": 118.4,
  "artifacts_mb": 41.2
}
```
- Also attach Docker labels `--label bug_finder.run_id=<run_id> --label bug_finder.attempt=<N>` when building the `docker run` command so `docker events` and any host monitor can join container lifecycle events directly back to `run_id` and `langsmith_url`.
- In LangSmith, log `container_exit_code`, `oom_killed`, `duration_ms`, and `peak_memory_mb` onto the `docker_playwright_sandbox` tool span (via `run.metadata` or return fields in `ReproProof`) so debugging starts from **either** side: click from a log/alert into `langsmith_url`, or read container health right inside the LangSmith trace.

---

## 5. Three Candidate Stacks (Trade-offs for Decision)

> No option is selected here. Choose based on how much dashboard UI, alerting, and historical search you want *right now* vs. keeping VPS RAM/ops near zero.

### Option 1: Zero-Daemon Minimal
**Components:** `structlog` (JSONL + `stderr`) + `psutil` (orchestrator RSS/CPU + `/` disk free sampled at stage/attempt boundaries) + host-side `docker_runner.py` enhancements (drop `--rm` for `inspect` + `finally: docker rm -f`, or `docker events` thread + container labels + `cgroup v2` `memory.peak` check) + `RotatingFileHandler` (or logrotate) + artifact pruning policy + LangSmith `trace_id`/`get_url()` correlation.

- **Estimated overhead:** **~5–15 MB RAM** inside the existing Python process; **0 extra containers/daemons**; negligible CPU. Disk capped via log rotation + artifact TTL.
- **Cost:** **`$0`**.
- **Pros:**
  - Simplest possible architecture; zero new services to secure, upgrade, or keep alive.
  - **Solves the `--rm` blind spot directly** at the launcher where 100% of Playwright containers start and stop.
  - Full `run_id` + `langsmith_url` correlation in one greppable/searchable JSONL file (`jq` / `duckdb`).
- **Cons:**
  - No web dashboard, no graphs, no historical host-level charts across non-orchestrator services (Redis, Postgres, target apps).
  - No built-in outbound alerting unless you write a small webhook helper (e.g., Slack/Discord POST on `oom_killed` or `disk_free < 15%`).
- **Failure modes:**
  - If the orchestrator crashes hard (`SIGKILL`), no separate watcher notices it went down.
  - Using inspect-then-`docker rm` without a startup/cron reaper can leak exited containers if Python dies mid-run.
- **Graduate when:** You run continuous webhook workers, want live/historical VPS graphs for Postgres/Redis/target apps, or need external alerts when the orchestrator itself dies.

---

### Option 2: Lightweight Self-Hosted OSS on VPS
**Components:** **Option 1's Python JSONL + `psutil` + launcher OOM capture** (still needed so `--rm` containers aren't blind-spotted!) **+** **Beszel** (host/long-lived container history + disk/RAM/CPU alerts) **+** **Dozzle** (live Docker log streaming + OOM/die event alerts). *(Alternative heavier variant: Netdata for 1s resolution if willing to spend ~200–350 MB RAM, or single-node VictoriaLogs if full-text historical log search becomes essential.)*

- **Estimated overhead:**
  - Beszel Hub + Agent: **~20–75 MB RAM**.
  - Dozzle: **~15 MB RAM**.
  - **Total:** **~35–90 MB RAM** (<1% of `15 GiB`), minimal CPU, tiny SQLite disk usage (Beszel).
  - *(With Netdata instead of Beszel: ~200–350 MB RAM.)*
- **Cost:** **`$0`** (all MIT; Netdata core GPL-3.0+).
- **Pros:**
  - Real web UIs for VPS disk, RAM, CPU, long-lived containers (target app, Postgres, Redis), and live Docker logs.
  - Built-in threshold & Docker-event alerting (Beszel -> Discord/Telegram/SMTP/webhook; Dozzle -> Slack/Discord/ntfy/webhook, including `oom` events).
  - Still well under 100 MB RAM — leaves maximum headroom for concurrent 2 GiB Playwright sandboxes.
- **Cons:**
  - Beszel's **60s poll interval** still misses short-lived 5–30s Playwright containers (must pair with launcher instrumentation or Dozzle `oom` event alerts).
  - Dozzle is **stateless** — no historical search over exited containers' logs.
  - Exposes 2 lightweight admin UIs (must keep behind Cloudflare Access / SSH tunnel, never open publicly) and mounts `/var/run/docker.sock` (treat socket access carefully; read-only where supported).
- **Failure modes:**
  - If the entire VPS freezes or dies, self-hosted monitors die with it (no external dead-man's switch).
  - Docker socket mount broadens blast radius if either admin UI is ever misconfigured publicly.
- **Graduate when:** You need historical full-text log search across multiple services, multi-host VPS monitoring, or external uptime alerting independent of the VPS.

---

### Option 3: OTel + Managed Free Tier (+ `ONE-7` Scale-Up Path)
**Components:** **Option 1's launcher OOM/peak-memory capture** + **OpenTelemetry Python SDK** (`opentelemetry-sdk`) exporting traces via OTel Collector (or direct HTTP OTLP) to **LangSmith** (`/otel/v1/traces`, within 5k traces/mo) **+** **Grafana Cloud Free** (50 GB logs, 50 GB traces, 10k active metric series, 14-day retention, 3 users) via **Grafana Alloy** shipper — *or* **Sentry Developer** (errors/exceptions only, 5k errors/mo, 1 user, 30-day retention) / **Better Stack Free** (3 GB logs/traces, 3-day retention, 10 uptime monitors for external dead-man's switch).

- **Estimated overhead:**
  - OTel SDK in Python: moderate CPU/RAM (background batch thread).
  - Grafana Alloy (or OTel Collector) shipper: ~50–150 MB RAM depending on pipelines.
- **Cost:** **`$0` within hard free-tier caps** — then jumps sharply on paid tiers (Grafana Pro `$19/mo` base + usage; LangSmith Plus `$39/seat/mo`; Sentry Team `~$26–29/mo`; Better Stack `$29–34/mo` per responder + usage).
- **Pros:**
  - **External persistence & uptime:** alerts still fire even if the VPS dies or fills its disk.
  - **Zero self-hosted DB/TSDB ops:** no Prometheus/Loki/ClickHouse memory tuning or AGPL hosting concerns.
  - **Clean `ONE-7` scale-up path:** vendor-neutral OTel Collector can later fan out traces to LangSmith + Tempo/Datadog/Honeycomb/self-hosted VictoriaMetrics without rewriting orchestrator instrumentation.
- **Cons:**
  - **Hard free-tier ceilings drop data silently** (e.g., Grafana Cloud `10k` active series is easy to blow past if `container_name` or `run_id` ever leaks into metric labels; Better Stack's `3-day` retention is very short).
  - **More moving parts early on:** OTel SDK + Collector/Alloy config + API keys/secrets + sampling rules.
  - **LangSmith `/otel/v1/traces` is traces-only** — still needs a separate backend for logs and host/container metrics.
- **Failure modes:**
  - High-cardinality label mistake (`run_id` on metrics) exhausts Grafana Cloud's 10k series limit fast and silently drops metrics.
  - Outbound network outage or expired API token drops telemetry during an incident unless local JSONL fallback is also kept.
- **Graduate when:** Running production traffic across multiple hosts/workers, multiple engineers need shared dashboards/on-call paging, or volume approaches free-tier caps (`ONE-7` trigger: evaluate paid tier vs. self-hosted VictoriaMetrics + VictoriaLogs).

---

### Side-by-Side Decision Summary

| Dimension | Option 1: Zero-Daemon Minimal | Option 2: Minimal Self-Hosted OSS | Option 3: OTel + Managed Free Tier |
| --- | --- | --- | --- |
| **Extra VPS RAM** | ~5–15 MB (in-process) | ~35–90 MB (Beszel + Dozzle) | ~50–150 MB (Alloy/Collector + SDK) |
| **Extra Containers** | 0 | 2 | 0–1 (shipper) |
| **Cost** | `$0` | `$0` | `$0` (hard-capped; paid jump later) |
| **Catches `--rm` OOMs?** | Yes (via launcher hook) | Yes (with launcher hook + Dozzle events) | Yes (with launcher hook) |
| **Web UI & Graphs** | No (CLI / `jq` / LangSmith) | Yes (host, long-lived containers, live logs) | Yes (managed SaaS + external uptime) |
| **Survives VPS Death?** | No | No | Yes |
| **Ops Complexity** | Lowest | Low | Medium |

---

## 6. Sources

### Repository Files Read
- [event_logger.py](file:///home/dev/bug-finder-orchestrator/src/orchestrator/event_logger.py)
- [cli.py](file:///home/dev/bug-finder-orchestrator/src/orchestrator/cli.py)
- [state.py](file:///home/dev/bug-finder-orchestrator/src/orchestrator/state.py)
- [repro_exec.py](file:///home/dev/bug-finder-orchestrator/src/orchestrator/repro_exec.py)
- [docker_runner.py](file:///home/dev/bug-finder-orchestrator/src/sandbox/docker_runner.py)
- [container_entry.py](file:///home/dev/bug-finder-orchestrator/src/sandbox/container_entry.py)
- [tech-stack.md](file:///home/dev/bug-finder-orchestrator/docs/tech-stack.md)
- [vps-sandbox-design.md](file:///home/dev/bug-finder-orchestrator/docs/vps-sandbox-design.md)
- [GEMINI.md](file:///home/dev/bug-finder-orchestrator/GEMINI.md)

### Primary External Sources
- **Python & Instrumentation:**
  - Python `logging` & `logging.handlers`: https://docs.python.org/3/library/logging.html , https://docs.python.org/3/library/logging.handlers.html
  - `structlog`: https://github.com/hynek/structlog
  - `loguru`: https://github.com/Delgan/loguru
  - `psutil`: https://github.com/giampaolo/psutil , https://psutil.readthedocs.io/
  - OpenTelemetry Python: https://github.com/open-telemetry/opentelemetry-python , https://opentelemetry.io/docs/languages/python/
- **Self-Hosted OSS Monitors:**
  - Beszel: https://github.com/henrygd/beszel , https://beszel.dev/
  - Dozzle: https://github.com/amir20/dozzle , https://dozzle.dev/
  - Netdata: https://github.com/netdata/netdata , https://learn.netdata.cloud/
  - VictoriaMetrics & VictoriaLogs: https://docs.victoriametrics.com/ , https://github.com/VictoriaMetrics/VictoriaLogs
  - Prometheus: https://github.com/prometheus/prometheus , https://prometheus.io/docs/prometheus/latest/configuration/configuration/
  - cAdvisor: https://github.com/google/cadvisor
  - Grafana, Loki & Alloy: https://github.com/grafana/grafana , https://github.com/grafana/loki , https://github.com/grafana/alloy
  - Glances: https://github.com/nicolargo/glances , https://glances.readthedocs.io/
  - SigNoz: https://github.com/SigNoz/signoz , https://signoz.io/docs/install/self-hosted/docker-standalone/
- **Managed Free Tiers & LangSmith:**
  - Grafana Cloud pricing: https://grafana.com/pricing/
  - Better Stack pricing: https://betterstack.com/pricing
  - Sentry pricing: https://sentry.io/pricing/
  - LangChain / LangSmith pricing & OTel docs: https://www.langchain.com/pricing , https://docs.langchain.com/langsmith/trace-with-opentelemetry
- **Docker & Linux Kernel Cgroup v2:**
  - Docker `docker system events`: https://docs.docker.com/reference/cli/docker/system/events/
  - Docker container resource constraints (`--memory`, OOM killer): https://docs.docker.com/engine/containers/resource_constraints/
  - Docker logging drivers & rotation: https://docs.docker.com/engine/logging/
  - Linux Kernel cgroup v2 (`memory.peak`, `memory.events`, `oom_kill`): https://docs.kernel.org/admin-guide/cgroup-v2.html

### Unverified / Workload-Dependent Items
- **VictoriaLogs exact idle RAM/CPU footprint:** Official docs emphasize workload-dependent sizing (and "Compute Units" of 1 vCPU / 4 GB RAM for managed sizing) rather than quoting a fixed minimum idle MB figure for a single low-volume VPS. Measure locally on the VPS if Option 2 switches to VictoriaLogs.
- **Better Stack free-tier exact current extras:** Official pricing search snippets confirm `3 GB` logs, `3 GB` traces, `3-day` retention, `30 GB` metrics, and `10` monitors (3-min interval); exact exceptions/replay caps should be re-checked directly on `https://betterstack.com/pricing` before signing up.
- **Glances exact RAM usage:** Glances docs do not publish a single guaranteed RAM figure because memory scales with active plugins, Python version, and container count (~50–150 MB is a practical observed range).
- **Beszel/Dozzle exact RAM usage:** Official docs position both as ultra-lightweight Go binaries; the `~10–50 MB` (Beszel hub), `~8–25 MB` (Beszel agent), and `~15 MB` (Dozzle) figures reflect typical single-node observations and will vary slightly with container count and retention history.
- **Playwright `trace.zip` actual mean size:** The ~40 MB figure is taken from the `ONE-9` ticket context; no live VPS run artifacts were inspected during this read-only research pass.
