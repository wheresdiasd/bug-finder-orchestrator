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
inside the container (`BF_KEY_SOURCE=google`), uncommitted prompt and dataset edits run without
rebuilding images, and parallel stability runs share one checkout cleanly.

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

1. Ensures `var/runs` and `var/sites/none` exist and exports the `BF_*` env vars required by
   `compose.yaml` (`BF_KEY_SOURCE=google`, `BF_FOLDER`, `BF_VERSION`, `BF_UID`, `BF_GID`,
   `BF_DOCKER_GID`, `BF_SITE=none`).
2. Mounts `src/orchestrator/prompts`, `prompt_checks`, and `demo_app` read-only (`:ro`) over
   `/app/...` so uncommitted changes run immediately without `./bf build`.
3. When `--runs > 1`, pre-initializes the Compose network and `runner-socket` volume once with
   `--entrypoint true bug-finder` before fanning out `N` background containers.
4. Captures `free -h` before launch plus mid-run `docker stats --no-stream` and `free -h` at
   `t+15s` when `--runs > 1` (each prompt-eval container uses roughly 127 MiB of its 1 GiB limit).
5. Waits for all runs, runs `./bf stop` via an `EXIT` trap to remove the Compose network and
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
