# Agent Guide

Pointer file for coding agents working in `bug-finder-orchestrator`.

## Commands

- Run tests: `uv run --no-sync pytest -q`
- Container workflow: `./bf build`, `./bf start <branch>`, `./bf run "<report>"`, `./bf stop`

## Verification Skills

- Model presets & env sync: `.agents/skills/verify-model-presets/SKILL.md`
- Live docs & contract sync: `.agents/skills/verify-docs-sync/SKILL.md`
- Sensitive-change PR review: `.claude/skills/pr-human-review/SKILL.md`

## Key Code Entry Points

- Deterministic stage gates (`Stage1Result`, `Stage2Result`): `src/orchestrator/gates.py`
- `PagePlan` validation & Playwright script compilation: `src/orchestrator/page_steps.py`
- Sandbox outcome & proof schemas (`ReproOutcome`, `ReproProof`): `src/sandbox/results.py`
- Docker flags, timeouts, and `.heartbeat` polling: `src/sandbox/launch.py`
- Container runner & exit codes (`0`..`4`): `src/sandbox/container_entry.py`
- Multi-provider routing: `src/orchestrator/models.py` and `config/models.env`

## Live Documentation

- Overview & setup: `README.md`
- Sandbox isolation & exit code contract: `docs/vps-sandbox-design.md`
- Dependencies & stack: `docs/tech-stack.md`

## Hard Invariants

- Never read `.env` or print secret values.
- Never run LLM-generated scripts directly on the host; execute inside disposable Docker containers without `--network=host`.
- Keep the `pr-human-review` section in PR bodies for every file flagged by `.claude/skills/pr-human-review/scripts/review_points.py`.
