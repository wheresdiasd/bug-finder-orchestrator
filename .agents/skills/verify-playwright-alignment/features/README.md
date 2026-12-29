# Playwright alignment verification map

This directory is the maintained source for verifying Playwright version alignment between `uv.lock`, `docker/playwright-sandbox/Dockerfile`, the pytest drift guard, and the hardened sandbox container.

## Baseline preconditions

- Run commands from the repo root of the target checkout or worktree.
- Have `uv.lock`, `docker/playwright-sandbox/Dockerfile`, `.venv/bin/pytest`, and a reachable Docker daemon.
- Store evidence under `/home/dev/.local/share/bug-finder-verification-evidence/ONE-12/`.
- Never mutate tracked repo files during negative drift checks; copy to `/tmp/`.
- Build only under the disposable tag `bug-finder-sandbox:verify-one12` so existing images stay untouched.

## Driving conventions

- Run the Doctor checks in [SKILL.md](../SKILL.md) before building or running probes.
- Run pytest through `uv run --no-sync pytest` to avoid modifying `uv.lock` or `.venv`.
- Run container checks with `--rm --read-only --cap-drop=ALL --security-opt=no-new-privileges --network=none --tmpfs /tmp:rw,nosuid,size=128m --user pwuser`.
- Treat every command as literal and keep quoted paths and flags unchanged.
- Do not delete proof artifacts during cleanup.

## Proof and skip reporting

- Capture command output directly into the evidence directory with `tee`.
- Pair the passing drift-guard test with a negative probe confirming a mismatched `ARG PLAYWRIGHT_VERSION` fails.
- Pair static file alignment with a live headless Chromium launch inside the built container.
- Report any unreachable step with the exact command and unmet precondition (for example, Docker daemon unavailable).

## Feature entry contract

Each feature file starts with an H1 title and one paragraph describing the user-visible behavior, followed by four H2 sections in order:

1. `Sub-features` lists short IDs with one line for each behavior.
2. `How to get to it (user POV)` lists every user entry point.
3. `Driving it with <harness>` starts with `Preconditions:` and pairs each action with an exact command and observable result.
4. `Gotchas` lists traps that can waste or invalidate a verification run.

## Features

- [Playwright version sync](./playwright-sync.md) covers lockfile/Dockerfile alignment, the pytest drift guard, hardened container Chromium startup, and negative drift probing.
