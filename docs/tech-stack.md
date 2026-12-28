# Bug Finder Orchestrator tech stack

This document lists the languages, libraries, hosting locations, and open decisions for the Bug Finder Orchestrator. It reflects the current dependencies in `pyproject.toml`, the rules in `GEMINI.md`, and the system layout in `docs/architecture_v2.png`.

## Stack summary

| Layer | Technology | Hosting or runtime | Repo status |
| --- | --- | --- | --- |
| Language and runtime | Python 3.11 or newer, Node.js 18 or newer | Local machine and sandbox containers | Configured (`3.12` in `.python-version`, `>=3.11` in `pyproject.toml`) |
| Dependency manager | `uv` | Local machine and CI | Configured in `pyproject.toml` and `uv.lock` |
| Model provider and hosting | OpenAI API (default) via LangChain `init_chat_model` | OpenAI cloud (swappable per tier) | Installed via `langchain>=0.3.0`, `langchain-openai>=0.3.0` |
| Agent framework | LangChain and LangChain Deep Agents (`deepagents`) | Runs inside the orchestrator process | Installed (`langchain>=0.3.0`, `deepagents>=0.7.49`) |
| State machine orchestration | LangGraph (via `deepagents`) | Runs inside the orchestrator process | Active in Stage 2 via `deepagents` |
| Structured output schemas | Pydantic v2 | Runs inside the orchestrator process | Installed via `pydantic>=2.9.0` |
| Codebase retrieval | `feature_map.md` and `deepagents` `FilesystemMiddleware` | Runs inside the execution sandbox | Implemented in `src/orchestrator/repo_agent.py` (`FilesystemBackend(virtual_mode=True)` + `FilesystemPermission`). No vector database is used |
| Browser verification | Playwright and Chromium | Inside per-run Docker containers on VPS | Transitioning from local `repro_exec.py` (`STEP_HANDLERS`) to generated `repro.py` in Docker (`playwright>=1.49.0`); see [vps-sandbox-design.md](docs/vps-sandbox-design.md) |
| Execution sandboxes | Per-run Docker (`--rm`), `FilesystemBackend` / `git worktree`, optional `ModalSandbox` | Hostinger KVM 4 VPS (`srv2261724.hstgr.cloud`), optional Modal burst | Per-run Dockerized Playwright design defined in [vps-sandbox-design.md](docs/vps-sandbox-design.md); `modal` is not installed, add it if burst is needed |
| Tracing and evaluations | LangSmith | LangSmith cloud | Installed (`langsmith>=0.16.0`), `@traceable` wired across Stages 1–2 and Docker sandbox |
| Audit event log | Append-only JSONL file, later database | Outside the execution sandbox | Implemented in `src/orchestrator/event_logger.py` (JSONL); database backend planned |
| Real-time streaming layer | Redis Streams and SSE server | External service outside the sandbox | Planned. Not yet added to `pyproject.toml` |
| Live timeline UI | Web frontend consuming `text/event-stream` | Browser client | Planned. Framework and host are open decisions |

## Language and package management

The orchestrator requires Python 3.11 or newer (`>=3.11` in `pyproject.toml`, `3.12` in `.python-version`) to run `deepagents`. You manage Python packages and the virtual environment with `uv` and `uv.lock`.

In containers, keys come from Google Secret Manager through `google-auth`, and other settings are in `compose.yaml` and `config/models.env`. Outside containers, `BF_KEY_SOURCE=env` loads both from the shell or a local `.env` file through `python-dotenv`. See [Keys](../README.md#keys). Node.js 18 or newer is required to run Playwright browser binaries.

## Model hosting and routing

Models are hosted by external API providers (OpenAI by default). The orchestrator does not self-host model weights.

Every stage requests its client through a centralized `src/orchestrator/models.py` router backed by LangChain's provider-agnostic `init_chat_model(...)` with built-in request timeouts (`60s` for vision/triage, `120s` for coding) and retries (`max_retries=2`). The router picks a model based on the stage task:

- Vision model for bug reports that include screenshots.
- Fast model for intent extraction, investigation, reproduction, and triage classification.
- Coding model for fix planning and patch generation.

Default model identifiers in `src/orchestrator/models.py` are `openai:gpt-6-luna` for vision and triage and `openai:gpt-6.1-terra` for coding. Override any tier via `VISION_MODEL`, `TRIAGE_MODEL`, or `CODING_MODEL` (or legacy `OPENAI_*_MODEL`) in `config/models.env` for containers, or `.env` outside them, using `provider:model` syntax (bare names default to `openai:`).

## Agent orchestration and schemas

LangChain provides the model wrappers through `langchain>=0.3.0` and `langchain-core>=0.3.0`. Pydantic v2 (`pydantic>=2.9.0`) defines typed contracts such as `BugIntent`, `InvestigationSummary`, `ReproPlan`, `DiagnosticReport`, and `FixPlan`, enforced with `with_structured_output`.

Stages pass a shared state dictionary containing `intent`, `diagnosis`, `fix_plan`, and `scratchpad` instead of a growing chat transcript.

Tool-calling repo agents (Stages 2 through 4) standardize on **LangChain Deep Agents (`deepagents`)**, which runs on LangGraph and provides built-in filesystem middleware, declarative permissions, and swappable local and Modal sandbox backends.

## Codebase retrieval

The orchestrator does not use a vector database or embedding index. Stage 2 reads `feature_map.md` when present, then inspects the repository through `deepagents` `FilesystemMiddleware` (`ls`, `glob`, `grep`, and paginated `read_file`) backed by `FilesystemBackend(root_dir=..., virtual_mode=True)`.

Declarative `FilesystemPermission` rules run first-match-wins:
- Deny `.env`, `.env.*`, `.dev.vars`, `node_modules`, and `.git` before any allow rule.
- Allow read-only access on `/**` in Stages 2 and 3.
- Allow read and write access on `/**` in Stage 4 inside a disposable sandbox.

## Browser verification and execution sandboxes

Playwright (`playwright>=1.49.0`) with Chromium runs LLM-generated `repro.py` scripts inside disposable per-run Docker containers on the VPS, replacing custom `STEP_HANDLERS` and declarative `ReproPlan` steps. See [vps-sandbox-design.md](docs/vps-sandbox-design.md) for the full container specification, trust boundaries, and exit code contract.

- **Hard no-host-execution rule:** Never execute LLM-generated Playwright scripts directly on the Mac or VPS host. All generated scripts must run inside `docker run --rm` with `--read-only`, `--tmpfs /tmp`, `--cap-drop=ALL`, `--user pwuser`, `--memory=2g`, `--cpus=1`, no mounted secrets, and never `--network=host`.
- **Exit code and typed proof contract:** `src/sandbox/container_entry.py` maps execution results to strict exit codes (`0` = `passed`, `1` = `assertion_failed`, `2` = `script_error`, `3` = `env_error`). The host wrapper parses those exit codes plus per-attempt artifacts (`attempt_N/` with `console.json`, `network_errors.json`, `failure.png`, `trace.zip`) into a validated `ReproProof`.
- **Write isolation and optional cloud burst:** Stage 4 isolates code edits inside a detached `git worktree` (with `shutil.copytree` fallback for non-git fixtures) or disposable container before enabling `read_only=False` on `FilesystemBackend(virtual_mode=True)`. `langchain-modal` `ModalSandbox` remains an optional cloud burst target (`modal` is not installed today).

## Observability, evaluations, and telemetry

Two complementary layers record agent behavior outside the disposable sandboxes:

- **LangSmith.** Enabled via `langsmith>=0.16.0` and `@traceable` spans across `cli.py`, Stage 1, Stage 2 (`investigate`, `reproduce`, `classify`), and `run_in_docker`. Captures nested LLM prompts, `deepagents` tool loops, structured outputs, and Docker sandbox runs when `LANGSMITH_TRACING=true` and `LANGSMITH_API_KEY` are set. In containers, `compose.yaml` turns tracing on and the key comes from Google.
- **Event log.** Implemented in `src/orchestrator/event_logger.py` as an external append-only JSONL file, with an option to move to a database later. It currently records `stage_started`, `stage_completed`, and `stage_failed` events outside disposable sandboxes; per-tool and token-cost logging are planned.

## Real-time streaming UI

The live progress view is decoupled from agent execution so client connections do not slow down the pipeline:

1. The orchestrator and event log publish asynchronous state events to **Redis Streams**.
2. An **SSE server** subscribes to the Redis stream and pushes `text/event-stream` updates to connected browsers.
3. The **Live Timeline UI** renders active stage spinners, step progress, failing screenshots, and code diffs.

None of the streaming components are installed in the repository yet.

## VPS hosting and external triggers

The always-on control plane and remote development environment live on a Hostinger KVM 4 VPS (`srv2261724.hstgr.cloud`, 4 vCPU, 16 GB RAM, 200 GB NVMe).

```mermaid
flowchart LR
  SRC["External Event (GitHub Issue, Slack, Web Form)"] -->|"HTTPS POST webhook"| TUN["Cloudflare Tunnel + Access"]
  TUN -->|"127.0.0.1:8000"| API["FastAPI Receiver (HMAC + repo/actor/label allowlist)"]
  API -->|"enqueue job (202 Accepted)"| Q["Redis Queue"]
  Q --> W["Background Worker (Stages 1-4 + Deep Agents)"]
  W -->|"docker run --rm (no keys, 2 GB cap)"| BOX["Disposable Sandbox Container (target repo + Playwright)"]
  W <-->|"narrow MCP tools"| MCP["MCP Server (VPS)"]
  MCP <--> DB["Postgres + pgvector + tsvector (VPS)"]
```

- **Secret and network boundaries:** The VPS host keeps no key file. The orchestrator container reads its keys from Google when it starts, and it alone gets the certificate for that. Disposable per-run Docker containers (and optional `ModalSandbox` runs for burst scale) never mount host secrets and never use `--network=host`; see [vps-sandbox-design.md](docs/vps-sandbox-design.md) for full container lockdown specs (no concurrency cap is enforced yet).
- **Webhook security.** External triggers are planned only after Stages 3 and 4 work from the CLI. When enabled, the FastAPI receiver verifies webhook HMAC signatures with `hmac.compare_digest` and a replay window, enforces a repo, actor, and trigger-label allowlist, returns `202 Accepted`, and hands execution to background workers.
- **Ingress.** Cloudflare Tunnel (`cloudflared`) exposes the receiver over HTTPS without opening inbound ports `80` or `443` on `ufw`.

## Agent memory and knowledge pool (planned)

To let future OneUp workflows learn from lead interactions and chat comments without bloating prompts, persistent memory runs inside a Docker container on the VPS using **Postgres + `pgvector` + full-text search (`tsvector`)**.

Keeping relational data, exact keyword search, and vector embeddings in one Postgres instance avoids running a separate vector database and matches LangGraph's built-in Postgres store.

### Three-tier memory schema

1. **Episodic log (`interactions`).** Append-only raw events (`lead_id`, `channel`, `author`, `body`, `created_at`). Source of truth, never overwritten.
2. **Semantic facts (`lead_memories`).** Structured facts extracted after each interaction with `source_interaction_id`, `valid_from`, and `superseded_by` so updated facts replace stale ones instead of contradicting them. Stores the `pgvector` embedding and `tsvector` index for hybrid search.
3. **Procedural rules (`playbooks`).** Human-approved lessons learned from corrections. The model never auto-mutates production rules without review.

An **MCP server** on the VPS sits in front of Postgres and exposes narrow, audited tools (`get_lead_profile`, `search_memories`, `log_interaction`) rather than raw SQL.

### Reference studies and benchmarks

- [CoALA: Cognitive Architectures for Language Agents (arXiv:2309.02427)](https://arxiv.org/abs/2309.02427) — Episodic, semantic, and procedural memory model.
- [MemGPT (arXiv:2310.08560)](https://arxiv.org/abs/2310.08560) — Paging memory between a bounded context window and persistent storage.
- [Anthropic: Building Effective Agents](https://www.anthropic.com/engineering/building-effective-agents) — Practical guide to workflows versus autonomous agents.
- [LangChain: Context Engineering](https://www.langchain.com/blog/context-engineering) — Writing, selecting, compressing, and isolating agent context.
- [LangGraph](https://github.com/langchain-ai/langgraph) — Checkpointers and cross-thread persistent stores.
- [LongMemEval (arXiv:2410.10813)](https://arxiv.org/abs/2410.10813) — Benchmarks extraction, multi-session reasoning, temporal reasoning, knowledge updates, and abstention.
- [LoCoMo (arXiv:2402.17753)](https://arxiv.org/abs/2402.17753) — Benchmarks long-term recall across multi-session conversations.

## Environment variables

`.env.example` lists the settings for runs outside containers. Containers get their three keys from Google, as [Keys](../README.md#keys) explains. Planned integrations add the remaining variables below.

| Variable | Service | Required for | Status in `.env.example` |
| --- | --- | --- | --- |
| `OPENAI_API_KEY` | OpenAI API | All LLM and vision calls | Present |
| `VISION_MODEL` / `TRIAGE_MODEL` / `CODING_MODEL` | Any LangChain provider | Optional per-tier `provider:model` overrides (legacy `OPENAI_*_MODEL` also supported) | Present, commented out |
| `LANGSMITH_TRACING` / `LANGSMITH_API_KEY` / `LANGSMITH_PROJECT` | LangSmith | Nested tracing across stages, `deepagents`, and Docker sandbox | Present in `.env.example` |
| `MODAL_TOKEN_ID` | Modal | Optional burst Modal Sandboxes | Present, commented out |
| `MODAL_TOKEN_SECRET` | Modal | Optional burst Modal Sandboxes | Present, commented out |
| `REDIS_URL` | Redis Streams | Queueing jobs and streaming stage events | Planned, not yet added |
| `DATABASE_URL` | Postgres + `pgvector` | Persistent memory store and audit log | Planned, not yet added |

## Open hosting and architecture decisions

These choices are not finalized yet and remain open for you to decide:

- **Model IDs per tier.** Specific OpenAI model names for vision, triage, and coding stages.
- **Frontend stack and host.** Framework and hosting platform for the Live Timeline UI.
- **Burst sandbox threshold.** When to keep per-run sandboxes in Docker on KVM 4 versus bursting to `langchain-modal` `ModalSandbox`.
