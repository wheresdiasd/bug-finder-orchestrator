# Bug finder orchestrator

Bug finder orchestrator is a Python agent pipeline that reproduces, classifies, plans, and verifies software bug fixes inside disposable sandboxes.

## Architecture

The pipeline processes incoming bug reports through five stages:

1. **Model routing.** An entrypoint accepts text and optional screenshots, then selects the matching OpenAI model for each step.
2. **Intent extraction.** LangChain structured output with Pydantic extracts `is_bug_report`, the target page, expected behavior, actual behavior, `possible_failure`, and `missing_info`. Gate 1 stops non-bugs (`not_a_bug`) and routes vague bug reports through `exploratory_fallback` using `possible_failure`.
3. **Reproduction and classification.** The agent reads `feature_map.md` when present, searches the repository through `deepagents` `FilesystemMiddleware` with read-only permissions, and runs a declarative Playwright `ReproPlan`. Runtime console errors, network responses, and assertions classify the defect as `ui_functional`, `data_state`, `config_env`, `infra_dependency`, `unreproducible`, or `other`.
4. **Fix planning.** Reproduced code defects (`ui_functional`, `data_state`, `config_env`) with confidence at least `0.6` pass Gate 2 to a read-only planner. Infrastructure outages, unreproducible reports, and low-confidence diagnoses escalate to human review.
5. **Isolated patching and verification.** A `deepagents` fixer applies the plan inside a disposable local sandbox (`FilesystemBackend`) or `langchain-modal` `ModalSandbox` and replays the saved `repro_plan.json` until the assertion passes.

```mermaid
flowchart LR
	A["Bug report"] --> B["Extract intent"]
	B -->|"not_a_bug"| H1["Halt"]
	B -->|"complete or exploratory_fallback"| C["Reproduce and classify"]
	C -->|"Infra, unreproducible, or low confidence"| H2["Human review"]
	C -->|"Reproduced code defect"| D["Plan fix"]
	D --> E["Patch and verify in sandbox"]
```

## Prerequisites

- Python 3.11 or newer (`3.12` in `.python-version`)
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
