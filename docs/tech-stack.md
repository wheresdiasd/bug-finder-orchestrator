# Bug Finder Orchestrator tech stack

The languages, libraries and models that the bug finder uses, and the settings that choose a model. Exact dependency pins and version ranges live in [pyproject.toml](../pyproject.toml) and `uv.lock`. For the containers in one picture, see [Architecture and boundaries](https://github.com/wheresdiasd/bug-finder-orchestrator/wiki/Architecture-and-boundaries) in the wiki.

## Stack summary

| Layer | Technology | Runtime | Source of truth |
| --- | --- | --- | --- |
| Language and tooling | Python (`requires-python` in `pyproject.toml`, `3.12` in `.python-version`), `uv` | Host and containers | `pyproject.toml`, `uv.lock` |
| Model routing | LangChain `init_chat_model` with multi-provider adapters | Outbound HTTPS from orchestrator | `src/orchestrator/models.py` |
| Agent framework | `deepagents` on `langgraph` | Inside orchestrator process | `src/orchestrator/repo_agent.py` |
| Schemas and gates | Pydantic v2 (`with_structured_output`, computed fields) | Inside orchestrator process | `src/orchestrator/schemas.py`, `stage2_schemas.py`, `gates.py` |
| Codebase retrieval | `feature_map.md` + `deepagents` `FilesystemMiddleware` | Read-only virtual filesystem | `src/orchestrator/repo_agent.py` (no vector DB) |
| Browser verification | Playwright + Chromium in disposable Docker containers | Per-attempt sandbox container | `docker/playwright-sandbox/Dockerfile`, [vps-sandbox-design.md](vps-sandbox-design.md) |
| Run records | Python stdlib + Pydantic (`RunRecord` v1 JSON) | `recorder` container (`network_mode: none`, no keys) | `src/records/save.py`, `src/records/record.py`, [customer-data.md](customer-data.md) |
| Secrets | Google Secret Manager (`google-auth[requests]`) or `.env` (`python-dotenv`) | Loaded into memory at startup | `src/orchestrator/keys.py`, [Keys](../README.md#keys) |
| Tracing and logs | LangSmith (`@traceable`) + redacted append-only JSONL | Outside sandbox containers | `src/orchestrator/event_logger.py`, `redaction.py` |
| Dev and checks | `pytest`, `ruff`, `mypy` (strict, with the pydantic plugin), `pip-audit`, `pyyaml`, `playwright` | Local dev and CI | `[dependency-groups]` and `[tool.mypy]` in `pyproject.toml` |

<!-- Not in our code: PostgreSQL -->

**Database persistence is outside this repository.** `bug-finder-orchestrator` stops at writing `RunRecord` v1 files in `var/records/<run_id>.json`. Neon PostgreSQL persistence, migrations, `psycopg`, and database credentials belong to the separate private repository `wheresdiasd/bug-finder-database` (whose `main` branch currently holds only the bootstrap commit until its initial schema and one-shot `./bf-db send` sender merge). See [customer-data.md](customer-data.md).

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

## How the AI reads the website's code

- **Codebase retrieval:** No vector database or embedding index is used. Stage 2 loads `feature_map.md` (and architecture docs when present) and lets the investigation agent inspect files via `deepagents` `FilesystemMiddleware` backed by `FilesystemBackend(root_dir=..., virtual_mode=True)`.
- **Permission policy:** `build_repo_permissions` applies first-match-wins `FilesystemPermission` rules denying `.env`, `.env.*`, `.dev.vars`, `node_modules`, and `.git` before allowing read-only access (or read/write in a future fix stage).

## Observability

- **LangSmith:** `@traced` (`@traceable` with the function's own signature kept, in `src/orchestrator/tracing.py`) wraps CLI execution, Stage 1, Stage 2 (`investigate`, `reproduce`, `classify`), and each browser test that `reproduce` starts. `compose.yaml` enables tracing by default.
- **Event log:** `src/orchestrator/event_logger.py` writes append-only JSONL events outside the sandbox after passing each line through `src/orchestrator/redaction.py`. [Around a run](contracts.md#around-a-run) says what checks it.

## Settings

[Run the app](https://github.com/wheresdiasd/bug-finder-orchestrator/wiki/Run-the-app#settings) lists the settings for `./bf`. For runs without containers, see the comments in `.env.example`.
