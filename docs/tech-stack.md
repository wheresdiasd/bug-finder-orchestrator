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
| Dev and checks | `pytest`, `ruff`, `mypy` (strict, with the pydantic plugin), `pip-audit`, `pyyaml`, `playwright` | Local dev and CI | `[dependency-groups]` and `[tool.mypy]` in `pyproject.toml` |

## Model hosting and routing

`src/orchestrator/models.py` centralizes client creation through LangChain's `init_chat_model(...)` with timeouts (`60s` for vision/triage, `120s` for coding) and `max_retries=2`. Default packages cover OpenAI, Google Gemini, Anthropic, OpenRouter, Kimi, Ollama, and Azure OpenAI; Groq and AWS Bedrock are optional extras (`uv sync --extra groq|bedrock|all`).

Tier defaults (`VISION_MODEL`, `TRIAGE_MODEL`, `CODING_MODEL`) and per-stage overrides (`<STAGE>_MODEL`) use `provider:model` syntax (bare names default to `openai:`). Container runs (`./bf`) read model choices from `config/models.env`, while keys come from Google Secret Manager. Outside containers, `BF_KEY_SOURCE=env` loads keys and overrides from the shell or `.env`.

Each AI task looks for its model in this order: its own setting, its tier's setting, the older name `OPENAI_<TIER>_MODEL`, then the default in `models.py`.

| AI task | Own setting | Tier |
| --- | --- | --- |
| Read the report | `EXTRACT_INTENT_MODEL` | `TRIAGE_MODEL` |
| Read a report with a screenshot | None | `VISION_MODEL` |
| Plan the page steps | `REPRODUCE_MODEL` | `TRIAGE_MODEL` |
| Opinion on the failed step | `CLASSIFY_MODEL` | `TRIAGE_MODEL` |
| Find the code | `INVESTIGATE_MODEL` | `TRIAGE_MODEL` |

With a screenshot, `VISION_MODEL` replaces `EXTRACT_INTENT_MODEL`. No task uses `CODING_MODEL` yet, because it is for the fix stage.

## Agent orchestration, schemas, and retrieval

- **Shared state and typed contracts:** Stages pass a shared state dictionary rather than an unbounded chat log. Pydantic v2 models carry the data between stages, and `src/orchestrator/gates.py` computes progression deterministically from evidence. [contracts.md](contracts.md) describes each type, and what holds each promise.
- **Codebase retrieval:** No vector database or embedding index is used. Stage 2 loads `feature_map.md` (and architecture docs when present) and lets the investigation agent inspect files via `deepagents` `FilesystemMiddleware` backed by `FilesystemBackend(root_dir=..., virtual_mode=True)`.
- **Permission policy:** `build_repo_permissions` applies first-match-wins `FilesystemPermission` rules denying `.env`, `.env.*`, `.dev.vars`, `node_modules`, and `.git` before allowing read-only access (or read/write in a future fix stage).

## Browser sandbox and container layout

`./bf` runs three Docker Compose services defined in `compose.yaml`:

- **`bug-finder`:** Orchestrator container with outbound internet, `/run/identity` read-only, and no Docker access.
- **`runner`:** `src/sandbox/runner_service.py` with `/var/run/docker.sock`, no keys, and `network_mode: none`. Manages a pool of `website` copies (`BF_COPIES`, default `5`) and starts one sandbox container per test.
- **`website`:** Scaled target app copies with `network_mode: none`. Each sandbox container joins one copy's loopback network (`--network container:<website>`).

Playwright runs inside `docker/playwright-sandbox/Dockerfile` (`mcr.microsoft.com/playwright/python`, kept aligned with `uv.lock`). `src/sandbox/check_spec.py`, `launch.py`, `docker_runner.py`, `container_entry.py`, and `safe_results.py` enforce isolation, structured JSON check validation at both the runner and sandbox seams, heartbeat timeouts, symlink-safe artifact reads, and strict exit codes (`0`..`4`). See [vps-sandbox-design.md](vps-sandbox-design.md) for the full contract.

## Observability

- **LangSmith:** `@traced` (`@traceable` with the function's own signature kept, in `src/orchestrator/tracing.py`) wraps CLI execution, Stage 1, Stage 2 (`investigate`, `reproduce`, `classify`), and each browser test that `reproduce` starts. `compose.yaml` enables tracing by default.
- **Event log:** `src/orchestrator/event_logger.py` writes append-only JSONL events outside the sandbox after passing each line through `src/orchestrator/redaction.py`. [Around a run](contracts.md#around-a-run) says what checks it.

## Settings

[Run the app](https://github.com/wheresdiasd/bug-finder-orchestrator/wiki/Run-the-app#settings) lists the settings for `./bf`. For runs without containers, see the comments in `.env.example`.

## Planned (not yet in repo)

- **Stage 4 fix verification:** Isolated edits in a detached `git worktree` or disposable container, replaying the failing check to verify `FAIL -> PASS`.
- **External triggers and live UI:** Start a run from an outside event, and follow it on a live page.
- **Persistent memory:** Remember earlier runs and the lessons that a person approved.
