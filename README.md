# Bug finder orchestrator

Bug finder orchestrator is a Python agent pipeline that reproduces, classifies, plans, and verifies software bug fixes inside disposable sandboxes.

## Architecture

The pipeline processes incoming bug reports through five stages:

1. **Model routing.** An entrypoint accepts text and optional screenshots. Each step then uses its own model, set in `config/models.env` for containers.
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
- Outside containers: a key for each model provider you use (OpenAI by default)

## Run in containers

This is the safest way to run it. A bug report or test script can't reach your keys, the server or the internet through the browser test.

1. Set up the certificate described in [Keys](#keys). Model choices go in `config/models.env`.
2. Build the images: `./bf build`
3. Start a website branch: `./bf start test/waitlist-header-click`
4. Analyse a report: `./bf run "The join button in the header does nothing"`
5. Stop it: `./bf stop`

| Container | Has keys | Has internet | Controls Docker |
|---|---|---|---|
| `bug-finder` | Yes | Yes | No |
| `runner` | No | No | Yes |
| `website` | No | No | No |
| Browser test (one per attempt) | No | No | No |

Up to five browser tests run at the same time, each with its own copy of the website. Set `BF_COPIES` to a lower number on a computer with less than 16 GB of memory, then run `./bf stop` before the next `./bf start`. A browser test and its website copy share one private loopback connection, so the test opens `http://127.0.0.1:5173/` and nothing else. The runner restarts the copy before each test, so tests don't affect each other. Results are in `var/runs`, logs in `var/logs`. Cloudflare's bot check is replaced by a stand-in, because it needs the internet.

Two folders, such as two git worktrees, can run at the same time. Each has its own images and containers, and `./bf` only touches those of its own folder, so run `./bf build` once in each. Every website copy uses about 0.9 GB of memory, so two folders with five copies each need about 9 GB before any browser opens. On a computer with 16 GB, use `BF_COPIES=2` for each. Run `./bf stop` before you move or rename a folder. If something is still running from a moved folder, or from before folders had their own names (`bug-finder`), find its name with `docker compose ls` and run `COMPOSE_PROJECT_NAME=<name> ./bf stop`.

Set `BF_SITE_REPO` if the website copy isn't in `targets/oneup-landing`.

Runs are recorded in LangSmith, in the project `bug-finder-orchestrator`. The settings are in `compose.yaml`, because they aren't secret. To turn recording off for one run, put `LANGSMITH_TRACING=false` before `./bf run`.

## Keys

In containers, the bug finder reads its own keys from Google Secret Manager each time it starts. The server then holds no file with an app key in it, only a certificate, and nobody can see a key by inspecting the container.

The bug finder shows Google a certificate to prove which app it is. Google answers with short-lived access to only these keys:

| Name in the code | Name in Google |
|---|---|
| `ANTHROPIC_API_KEY` | `bug-finder-prod-anthropic-api-key` |
| `GEMINI_API_KEY` | `bug-finder-prod-gemini-api-key` |
| `LANGSMITH_API_KEY` | `bug-finder-prod-langsmith-api-key` |

If a key is missing, empty or refused, the run stops and says which one. It never tries another source. Containers can therefore use only Anthropic and Gemini models.

### Set up the certificate

`./bf run` looks in `~/.config/bug-finder-identity`. To use another folder, set `BF_IDENTITY_DIR` to its full path. User ID 1000 must be able to read these four files:

| File | What it is | Secret |
|---|---|---|
| `private-key.pem` | Proves the certificate is ours | Yes |
| `certificate.pem` | Says which app this is | No |
| `certificate-config.json` | Says where the two files above are | No |
| `credential-config.json` | Says which Google setup to sign in to | No |

Only the `bug-finder` container gets this folder. It sees it read only, at `/run/identity`, so the paths inside both JSON files start with that. Never put the private key of the authority that signed the certificate in this folder.

The certificate script on the server fills in the Google project number in `credential-config.json`. The project id is in `src/orchestrator/keys.py`.

### Replace a key or the certificate

- **A key:** add a new version in Google, then change its version number in `src/orchestrator/keys.py` and run `./bf build`.
- **The certificate:** Google accepts one for at most 390 days. `./bf run` warns you during the last 30. Make a new one in a new folder and add its authority to Google next to the old one. Test it with `BF_IDENTITY_DIR=<new folder> ./bf run "..."`, then switch folders and remove the old authority from Google.

### Remove an old `.env`

Containers no longer get keys from `.env`. Docker Compose still reads other settings from it, such as `BF_COPIES` and `LANGSMITH_TRACING`. Before you delete it, check that those match the defaults in `compose.yaml`.

## Run without containers

Use this for development. Here the keys come from your shell or a local `.env`, not from Google.

1. Copy the environment template and set your keys in `.env`:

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

4. Say where the keys come from when you run a command. There is no default, because a run on the wrong keys is hard to notice:

```bash
BF_KEY_SOURCE=env uv run python -m src.orchestrator.cli --help
```

`python -m prompt_checks.run_checks` needs `BF_KEY_SOURCE=env` too.
