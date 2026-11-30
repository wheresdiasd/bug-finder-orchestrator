# Bug finder orchestrator

Bug finder orchestrator is a Python agent pipeline that reproduces, classifies, plans, and verifies software bug fixes inside disposable sandboxes.

## Architecture

The pipeline processes incoming bug reports through five stages:

1. **Model routing.** An entrypoint accepts text and optional screenshots, then selects the matching OpenAI model for each step.
2. **Intent extraction.** LangChain structured output with Pydantic extracts the target page, expected behavior, actual behavior, and missing preconditions. Reports that lack reproduction details stop early and request clarification.
3. **Reproduction and classification.** The agent reads a plain-text feature map, searches the monorepo directly, and runs a scratch Playwright test. Runtime console errors, network responses, and test assertions classify the defect as `ui_functional`, `data_state`, `config_env`, `infra_dependency`, `unreproducible`, or `other`.
4. **Fix planning.** Defects that affect application code pass to a read-only planner. Infrastructure outages and unreproducible reports route to human review.
5. **Isolated patching and verification.** A fixer applies the plan inside a disposable local or Modal sandbox and re-runs the failing Playwright test until the assertion passes.

```mermaid
flowchart LR
	A["Bug report"] --> B["Extract intent"]
	B -->|"Missing info"| H1["Ask user"]
	B -->|"Complete"| C["Reproduce and classify"]
	C -->|"Infra or unreproducible"| H2["Human review"]
	C -->|"Code defect"| D["Plan fix"]
	D --> E["Patch and verify in sandbox"]
```

## Prerequisites

- Python 3.10 or newer
- [uv](https://docs.astral.sh/uv/)
- Node.js 18 or newer for Playwright browsers
- An OpenAI API key

## Setup

1. Copy the environment template and set `OPENAI_API_KEY` in `.env`:

```bash
cp .env.example .env
```

2. Install the Python dependencies with `uv`:

```bash
uv sync
```

3. Install the Chromium browser binary for Playwright:

```bash
uv run playwright install chromium
```
