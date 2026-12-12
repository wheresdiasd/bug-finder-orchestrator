# Bug Finder Orchestrator tech stack

This document lists the languages, libraries, hosting locations, and open decisions for the Bug Finder Orchestrator. It reflects the current dependencies in `pyproject.toml`, the rules in `GEMINI.md`, and the system layout in `docs/architecture_v2.png`.

## Stack summary

| Layer | Technology | Hosting or runtime | Repo status |
| --- | --- | --- | --- |
| Language and runtime | Python 3.11 or newer, Node.js 18 or newer | Local machine and sandbox containers | Currently pinned to 3.10 in `.python-version`; bumping to 3.11+ for `deepagents` |
| Dependency manager | `uv` | Local machine and CI | Configured in `pyproject.toml` and `uv.lock` |
| Model provider and hosting | OpenAI API | OpenAI cloud | Installed via `langchain-openai>=0.3.0` |
| Agent framework | LangChain and LangChain Deep Agents (`deepagents`) | Runs inside the orchestrator process | `langchain` installed; migrating Stage 2+ repo agents to `deepagents` |
| State machine orchestration | LangGraph (via `deepagents`) | Runs inside the orchestrator process | Adopted through `deepagents` for agent tool loops and middleware |
| Structured output schemas | Pydantic v2 | Runs inside the orchestrator process | Installed via `pydantic>=2.9.0` |
| Codebase retrieval | `feature_map.md` and `deepagents` `FilesystemMiddleware` | Runs inside the execution sandbox | Migrating from custom `src/orchestrator/repo_tools.py` to `FilesystemBackend(virtual_mode=True)` + `FilesystemPermission` rules. No vector database is used |
| Browser verification | Playwright and Chromium | Runs inside the execution sandbox | Installed via `playwright>=1.49.0` |
| Execution sandboxes | Local `FilesystemBackend`, then `langchain-modal` `ModalSandbox` | Local machine first, then Modal cloud | `modal>=0.73.0` installed; `langchain-modal` planned for cloud sandbox phase |
| Tracing and evaluations | Braintrust | Braintrust cloud | Planned. Not yet added to `pyproject.toml` |
| Audit event log | Append-only JSONL file, later database | Outside the execution sandbox | Planned |
| Real-time streaming layer | Redis Streams and SSE server | External service outside the sandbox | Planned. Not yet added to `pyproject.toml` |
| Live timeline UI | Web frontend consuming `text/event-stream` | Browser client | Planned. Framework and host are open decisions |

## Language and package management

The orchestrator targets Python 3.11 or newer (`deepagents` requirement; `.python-version` and `pyproject.toml` currently sit at 3.10 and bump to 3.11+ during the `deepagents` migration). You manage Python packages and the virtual environment with `uv` and `uv.lock`.

Configuration values load from a local `.env` file through `python-dotenv>=1.0.1`. Node.js 18 or newer is required to run Playwright browser binaries.

## Model hosting and routing

OpenAI hosts all language and vision models. The orchestrator does not self-host model weights.

Every stage requests its client through `langchain-openai` and a shared `get_model` router function. The router picks an OpenAI model based on the stage task:

- Vision model for bug reports that include screenshots.
- Fast model for intent extraction and triage classification.
- Coding model for fix planning and patch generation.

Exact OpenAI model identifiers for each tier are not pinned in code yet.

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

Playwright (`playwright>=1.49.0`) with Chromium runs declarative `ReproPlan` steps through `src/sandbox/runner.py` with tracing enabled. Each run captures console errors, HTTP 4xx and 5xx responses, screenshots, `repro_plan.json`, and `trace.zip`.

Code edits and Playwright tests run inside disposable sandboxes that destroy their state when a session ends:

- Local prototype phase uses `deepagents` `FilesystemBackend(virtual_mode=True)` on isolated local directories.
- Production phase swaps the backend to `langchain-modal` `ModalSandbox` hosted on Modal cloud via `modal>=0.73.0`.

## Observability, evaluations, and telemetry

Two complementary layers record agent behavior outside the disposable sandboxes:

- **Braintrust.** Planned for LLM tracing, prompt and pipeline evaluations, dataset scoring, and regression tracking across runs. The Braintrust SDK is not in `pyproject.toml` yet.
- **Event log.** Planned as an external append-only JSONL file, with an option to move to a database later. It records tool calls, stage transitions, errors, artifact paths, and token costs.

## Real-time streaming UI

The live progress view is decoupled from agent execution so client connections do not slow down the pipeline:

1. The orchestrator and event log publish asynchronous state events to **Redis Streams**.
2. An **SSE server** subscribes to the Redis stream and pushes `text/event-stream` updates to connected browsers.
3. The **Live Timeline UI** renders active stage spinners, step progress, failing screenshots, and code diffs.

None of the streaming components are installed in the repository yet.

## Environment variables

The repository template in `.env.example` defines current credentials. Planned integrations add the remaining variables below.

| Variable | Service | Required for | Status in `.env.example` |
| --- | --- | --- | --- |
| `OPENAI_API_KEY` | OpenAI API | All LLM and vision calls | Present |
| `MODAL_TOKEN_ID` | Modal | Remote Modal Sandboxes | Present, commented out |
| `MODAL_TOKEN_SECRET` | Modal | Remote Modal Sandboxes | Present, commented out |
| `BRAINTRUST_API_KEY` | Braintrust | Tracing and eval uploads | Planned, not yet added |
| `REDIS_URL` | Redis Streams | Publishing and subscribing to stage events | Planned, not yet added |

## Open hosting and architecture decisions

These choices are not finalized yet and remain open for you to decide:

- **Orchestrator service host.** Where the Python API and worker process will deploy in production, such as Modal, Fly.io, Railway, or a cloud container service.
- **Model IDs per tier.** Specific OpenAI model names for vision, triage, and coding stages.
- **Redis and SSE host.** Managed Redis provider and host for the SSE server.
- **Frontend stack and host.** Framework and hosting platform for the Live Timeline UI.
