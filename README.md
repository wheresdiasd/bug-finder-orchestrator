# Bug finder orchestrator

Bug finder orchestrator is a Python agent pipeline that reproduces, classifies, plans, and verifies software bug fixes inside disposable sandboxes.

## Architecture

The pipeline processes incoming bug reports through five stages:

1. **Model routing.** An entrypoint accepts text and optional screenshots, then selects the configured provider and model for each step (`config/models.env` uses `google_genai` and `anthropic` by default for `./bf` container runs; `OPENAI_API_KEY` is the host/non-`./bf` default in `src/orchestrator/models.py`).
2. **Intent extraction.** LangChain structured output with Pydantic extracts `is_bug_report`, the target page, expected behavior, actual behavior, `possible_failure`, and `missing_info`. Gate 1 stops non-bugs (`not_a_bug`) and routes vague bug reports through `exploratory_fallback` using `possible_failure`.
3. **Trying the page.** The model reads the report and the site's `feature_map.md`, and returns steps such as "click `menu-open`, see `menu-panel`". It never writes code. Our code rejects any element name that isn't in the map, then does the steps in a real browser, once for every way into the feature. If every step works, the run ends with `not_reproduced` and no model can change that.
4. **Judging and finding the code.** When a step fails, a model decides whether it is the reported bug, a different problem or a setup problem. A plan that was wrong is corrected once. Only a proven bug starts the code search. Every file it names needs a line quoted from that file, and our code checks the quote. Everything else goes to human review with a `stop_reason`. A repository without a `feature_map.md` can't be tested.
5. **Fixing (not built yet).** A planner proposes a change, and a `deepagents` fixer applies it in a disposable copy and runs the failed browser steps again until they pass.

```mermaid
flowchart LR
	A["Bug report"] --> B["Extract intent"]
	B -->|"not_a_bug"| H1["Halt"]
	B -->|"Bug report"| C["Plan the steps from the feature map"]
	C --> D["Try every way in, in a browser"]
	D -->|"Every step works, or a setup problem"| H2["Human review"]
	D -->|"A step fails"| E["Judge the failed step"]
	E -->|"Steps were wrong, once"| C
	E -->|"Not this bug"| H2
	E -->|"Bug proven"| F["Find the code and quote it"]
	F --> G["Plan and verify a fix (not built yet)"]
```

## Prerequisites

- Python 3.11 or newer (`3.12` in `.python-version`)
- [uv](https://docs.astral.sh/uv/)
- Node.js 18 or newer for Playwright browsers
- API key(s) for your configured model providers (`config/models.env` uses `google_genai` and `anthropic` by default; `OPENAI_API_KEY` is the host/non-`./bf` default)

## Run in containers

This is the safest way to run it. A bug report or test script can't reach your keys, the server or the internet through the browser test.

1. Put your model keys in `.env` (copy `.env.example`). Model choices go in `config/models.env`.
2. Build the images: `./bf build`
3. Start a website branch: `./bf start test/waitlist-header-click`
4. Analyse a report: `./bf run "The join button in the header does nothing"`
5. Stop everything: `./bf stop`

| Container | Has keys | Has internet | Controls Docker |
|---|---|---|---|
| `bug-finder` | Yes | Yes | No |
| `runner` | No | No | Yes |
| `website` | No | No | No |
| Browser test (one per attempt) | No | No | No |

Up to five browser tests run at the same time, each with its own copy of the website. Set `BF_COPIES` to a lower number on a computer with less than 16 GB of memory, then run `./bf stop` before the next `./bf start`. A browser test and its website copy share one private loopback connection, so the test opens `http://127.0.0.1:5173/` and nothing else. The runner restarts the copy before each test, so tests don't affect each other. Results are in `var/runs`, logs in `var/logs`. Cloudflare's bot check is replaced by a stand-in, because it needs the internet.

Set `BF_SITE_REPO` if the website copy isn't in `targets/oneup-landing`.

## Setup

1. Copy the environment template and set your provider API key(s) in `.env` (`GOOGLE_API_KEY`/`GEMINI_API_KEY` and `ANTHROPIC_API_KEY` for `./bf` defaults from `config/models.env`; `OPENAI_API_KEY` for host/non-`./bf` defaults):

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

## Tests

Run the test suite with:

```bash
uv run --no-sync pytest -q
```
