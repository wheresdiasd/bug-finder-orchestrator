---
name: container-prompt-eval
description: >-
  Run single, comparative (--compare), or N-way parallel live prompt evaluations inside the
  bug-finder Docker container using read-only mounts and Google Secret Manager mTLS. Use this
  skill when testing prompt changes, comparing two prompt versions, or measuring pass-rate
  variance across repeated live model runs.
---

# Container Prompt Eval

Runs `prompt_checks.run_checks` inside the built `bug-finder` container so real API keys stay
inside the container (`BF_KEY_SOURCE=google`), uncommitted code, prompt, and dataset edits run
without rebuilding images, and parallel stability runs share one checkout cleanly.

## What Comes From Where

- **From the checkout (no rebuild needed):** `src/` (mounted read-only at `/app/src`),
  `prompt_checks/` (`/app/prompt_checks`), `demo_app/` (`/app/demo_app`), and `config/models.env`
  (loaded by `compose.yaml`).
- **From the Docker image (rebuild with `./bf build` when changed):** Python runtime and
  installed packages in `/app/.venv` (built from `pyproject.toml` and `uv.lock`).

## Prerequisites

- Docker image built once via `./bf build`.
- Valid mTLS identity directory at `BF_IDENTITY_DIR` (default `~/.config/bug-finder-identity`).
- Confirm `docker info` succeeds before launching large parallel batches.

## Helper Script

Use [run_eval_containers.sh](./scripts/run_eval_containers.sh):

```bash
# Preview the exact command without calling Docker or spending tokens:
.agents/skills/container-prompt-eval/scripts/run_eval_containers.sh \
  --prompt all --runs 5 --out-dir /tmp/eval-dry --dry-run

# Single full 56-case run:
.agents/skills/container-prompt-eval/scripts/run_eval_containers.sh \
  --prompt all --out-dir /tmp/eval-run1

# Compare two immutable prompt versions side by side:
.agents/skills/container-prompt-eval/scripts/run_eval_containers.sh \
  --prompt extract_bug_intent --compare v4 v5 --out-dir /tmp/eval-cmp

# Parallel stability test (N concurrent read-only containers, no worktrees needed):
.agents/skills/container-prompt-eval/scripts/run_eval_containers.sh \
  --prompt all --runs 7 --out-dir /tmp/eval-stress-7

# Optional flags: --model <provider:model>, --limit <N>, --dry-run
```

## How It Works

1. Prints one line with the checkout's git commit and clean/dirty state (`CHECKOUT: commit=...
   tree=...`), and saves it to `--out-dir/checkout.txt` on non-dry runs so every result can be
   traced to its code. `--dry-run` validates arguments and prints the planned command without
   calling Docker.
2. Before any paid run, checks that `bug-finder:<version>` exists and compares `/app/pyproject.toml`
   and `/app/uv.lock` from the image byte for byte against the checkout in a `--network none`
   container with no keys or mounts. Stops with an error naming the file and telling you to run
   `./bf build` if the image is missing, was built before those files were copied in, or differs
   from the checkout (including edits to `pyproject.toml` that do not touch packages).
3. Ensures `var/runs` and `var/sites/none` exist and exports the `BF_*` env vars required by
   `compose.yaml` (`BF_KEY_SOURCE=google`, `BF_FOLDER`, `BF_VERSION`, `BF_UID`, `BF_GID`,
   `BF_DOCKER_GID`, `BF_SITE=none`).
4. Mounts `src`, `prompt_checks`, and `demo_app` read-only (`:ro`) over `/app/...` so
   uncommitted app, prompt, and dataset changes run immediately without `./bf build`.
5. When `--runs > 1`, pre-initializes the Compose network and `runner-socket` volume once with
   `--entrypoint true bug-finder` before fanning out `N` background containers.
6. Captures `free -h` before launch plus mid-run `docker stats --no-stream` and `free -h` at
   `t+15s` when `--runs > 1` (each prompt-eval container uses roughly 127 MiB of its 1 GiB limit).
7. Waits for all runs, runs `./bf stop` via an `EXIT` trap to remove the Compose network and
   `runner-socket` volume while preserving all logs in `--out-dir`, and prints:
   - exit code and duration summary,
   - per-prompt pass totals and percentages,
   - ranked failure frequency across all runs,
   - raw matching lines for any rate-limit or infra errors (ignoring decimal fractions like `0.9429`).

## Validation and Caveats

- Verify every run exits `0` and check `free -h` headroom before scaling past ~20 parallel
  containers.
- These runs use real paid tokens on Anthropic and Gemini, but they do not launch Playwright
  browsers or target website containers. Do not extrapolate the ~127 MiB container footprint to
  full `./bf run` end-to-end bug hunts.
- Confirm `./bf status` is empty after completion.
