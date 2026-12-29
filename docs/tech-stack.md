# Bug Finder Orchestrator tech stack

This document summarizes the languages, libraries, sandboxes, and planned integrations for the Bug Finder Orchestrator. Exact dependency pins and version ranges live in [pyproject.toml](../pyproject.toml) and `uv.lock`. For the containers in one picture, see [Architecture and boundaries](https://github.com/wheresdiasd/bug-finder-orchestrator/wiki/Architecture-and-boundaries) in the wiki.

## Stack summary

| Layer | Technology | Runtime | Source of truth |
| --- | --- | --- | --- |
| Language and tooling | Python (`requires-python` in `pyproject.toml`, `3.12` in `.python-version`), `uv` | Host and containers | `pyproject.toml`, `uv.lock` |
| Model routing | LangChain `init_chat_model` with multi-provider adapters | Outbound HTTPS from orchestrator | `src/orchestrator/models.py` |
| Agent framework | `deepagents` on `langgraph` | Inside orchestrator process | `src/orchestrator/repo_agent.py` |
| Schemas and gates | Pydantic v2 (`with_structured_output`, computed fields) | Inside orchestrator process | `src/orchestrator/schemas.py`, `stage2_schemas.py`, `gates.py` |
| Codebase retrieval | `feature_map.md` + `deepagents` `FilesystemMiddleware` | Read-only virtual filesystem | `src/orchestrator/repo_agent.py` (no vector DB) |
| Browser verification | Playwright + Chromium in disposable Docker containers | Per-attempt sandbox container | `docker/playwright-sandbox/Dockerfile`, [vps-sandbox-design.md](vps-sandbox-design.md) |
| Secrets | Google Secret Manager (`google-auth[requests]`) or `.env` (`python-dotenv`) | Loaded into memory at startup | `src/orchestrator/keys.py`, [Keys](../README.md#keys) |
| Tracing and logs | LangSmith (`@traceable`) + redacted append-only JSONL | Outside sandbox containers | `src/orchestrator/event_logger.py`, `redaction.py` |
| Dev and checks | `pytest`, `ruff`, `mypy`, `pip-audit`, `pyyaml`, `playwright` | Local dev and CI | `[dependency-groups]` in `pyproject.toml` |

## Model hosting and routing

`src/orchestrator/models.py` centralizes client creation through LangChain's `init_chat_model(...)` with timeouts (`60s` for vision/triage, `120s` for coding) and `max_retries=2`. Default packages cover OpenAI, Google Gemini, Anthropic, OpenRouter, Kimi, Ollama, and Azure OpenAI; Groq and AWS Bedrock are optional extras (`uv sync --extra groq|bedrock|all`).

Tier defaults (`VISION_MODEL`, `TRIAGE_MODEL`, `CODING_MODEL`) and per-stage overrides (`<STAGE>_MODEL`) use `provider:model` syntax (bare names default to `openai:`). Container runs (`./bf`) read model choices from `config/models.env`, while keys (`ANTHROPIC_API_KEY`, `GEMINI_API_KEY`, `LANGSMITH_API_KEY`) come from Google Secret Manager. Outside containers, `BF_KEY_SOURCE=env` loads keys and overrides from the shell or `.env`.

Each AI task looks for its model in this order: its own setting, its tier's setting, the older name `OPENAI_<TIER>_MODEL`, then the default in `models.py`.

| AI task | Own setting | Tier |
| --- | --- | --- |
| Read the report | `EXTRACT_INTENT_MODEL` | `TRIAGE_MODEL` |
| Read a report with a screenshot | None | `VISION_MODEL` |
| Plan the page steps | `REPRODUCE_MODEL` | `TRIAGE_MODEL` |
| Judge the failed step | `CLASSIFY_MODEL` | `TRIAGE_MODEL` |
| Find the code | `INVESTIGATE_MODEL` | `TRIAGE_MODEL` |

With a screenshot, `VISION_MODEL` replaces `EXTRACT_INTENT_MODEL`. No task uses `CODING_MODEL` yet, because it is for the fix stage.

## Agent orchestration, schemas, and retrieval

- **Shared state and typed contracts:** Stages pass a shared state dictionary rather than an unbounded chat log. Pydantic v2 models define `BugIntent`, `PagePlan`, `WayIn`, `WayResult`, `DiagnosticReport`, and `CodeCause`. `Stage1Result` and `Stage2Result` in `src/orchestrator/gates.py` compute progression deterministically from evidence.
- **Codebase retrieval:** No vector database or embedding index is used. Stage 2 loads `feature_map.md` (and architecture docs when present) and lets the investigation agent inspect files via `deepagents` `FilesystemMiddleware` backed by `FilesystemBackend(root_dir=..., virtual_mode=True)`.
- **Permission policy:** `build_repo_permissions` applies first-match-wins `FilesystemPermission` rules denying `.env`, `.env.*`, `.dev.vars`, `node_modules`, and `.git` before allowing read-only access (or read/write in a future fix stage).

## Browser sandbox and container layout

`./bf` runs three Docker Compose services defined in `compose.yaml`:

- **`bug-finder`:** Orchestrator container with outbound internet, `/run/identity` read-only, and no Docker access.
- **`runner`:** `src/sandbox/runner_service.py` with `/var/run/docker.sock`, no keys, and `network_mode: none`. Manages a pool of `website` copies (`BF_COPIES`, default `5`) and starts one sandbox container per test.
- **`website`:** Scaled target app copies with `network_mode: none`. Each sandbox container joins one copy's loopback network (`--network container:<website>`).

Playwright runs inside `docker/playwright-sandbox/Dockerfile` (`mcr.microsoft.com/playwright/python`, kept aligned with `uv.lock`). `src/sandbox/script_validator.py`, `launch.py`, `docker_runner.py`, `container_entry.py`, and `safe_results.py` enforce isolation, static AST checks, heartbeat timeouts, symlink-safe artifact reads, and strict exit codes (`0`..`4`). See [vps-sandbox-design.md](vps-sandbox-design.md) for the full contract.

## Observability

- **LangSmith:** `@traceable` wraps CLI execution, Stage 1, Stage 2 (`investigate`, `reproduce`, `classify`), and `run_in_docker`. `compose.yaml` enables tracing by default and loads `LANGSMITH_API_KEY` from Google Secret Manager.
- **Event log:** `src/orchestrator/event_logger.py` writes append-only JSONL lifecycle events (`stage_started`, `stage_completed`, `stage_failed`) outside the sandbox after passing payloads through `src/orchestrator/redaction.py`.

## Environment variables

See `.env.example` for non-container runs (`BF_KEY_SOURCE=env`) and `config/models.env` for container model choices. Core settings:

| Variable | Purpose |
| --- | --- |
| `BF_KEY_SOURCE` | `google` (Secret Manager in containers) or `env` (shell / `.env`) |
| `OPENAI_API_KEY`, `ANTHROPIC_API_KEY`, `GEMINI_API_KEY` (and other provider keys) | Model API authentication |
| `VISION_MODEL`, `TRIAGE_MODEL`, `CODING_MODEL`, `<STAGE>_MODEL` | Optional `provider:model` overrides |
| `LANGSMITH_TRACING`, `LANGSMITH_API_KEY`, `LANGSMITH_PROJECT`, `LANGSMITH_ENDPOINT` | LangSmith tracing configuration |
| `PLAYWRIGHT_SANDBOX_IMAGE`, `PLAYWRIGHT_DOCKER_NETWORK` | Optional sandbox overrides for non-`./bf` runs |
| `BF_COPIES`, `BF_IDENTITY_DIR` | `./bf` website copy count and identity directory |

## Planned (not yet in repo)

- **Stage 4 fix verification:** Isolated edits in a detached `git worktree` or disposable container, replaying the failing check to verify `FAIL -> PASS`.
- **External triggers and live UI:** FastAPI webhook receiver (behind Cloudflare Tunnel with HMAC and allowlist checks), Redis Streams queue/events, SSE server, and Live Timeline UI.
- **Persistent memory:** Postgres with `pgvector` and `tsvector` behind an MCP server for episodic logs, semantic facts, and human-approved playbooks.
