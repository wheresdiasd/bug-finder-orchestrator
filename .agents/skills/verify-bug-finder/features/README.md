# Verified Bug Finder Features

| Feature | Command | Page |
|---|---|---|
| Start site and runner | `./bf start <branch>` | [start-site.md](start-site.md) |
| Run a real bug report | `./bf run "<bug report>"` | [run-bug-report.md](run-bug-report.md) |
| Run a non-bug message | `./bf run "<non-bug text>"` | [run-not-a-bug.md](run-not-a-bug.md) |
| Stop site and clean up | `./bf stop` | [stop-site.md](stop-site.md) |

## Sub-features

- `start-site`: exports a committed website branch, builds `docker/website/Dockerfile`, and starts `runner` plus `website` containers.
- `run-bug-report`: runs Stage 1 intent extraction, Stage 2 Playwright reproduction in an isolated sandbox, classification, and read-only code investigation.
- `run-not-a-bug`: runs Stage 1 only and exits cleanly without starting Stage 2 or browser sandboxes.
- `stop-site`: tears down containers, volumes, networks, and any orphan analysis containers.

## How to get to it (user POV)

From the repository root as UID 1000, a user runs `./bf build`, `./bf start <branch>`, one or more `./bf run "<text>"` calls, and `./bf stop`.

## Driving it with verify.py

```bash
python3 .agents/skills/verify-bug-finder/scripts/verify.py doctor
python3 .agents/skills/verify-bug-finder/scripts/verify.py run
python3 .agents/skills/verify-bug-finder/scripts/verify.py paid --mode micro
python3 .agents/skills/verify-bug-finder/scripts/verify.py paid --mode full
```

## Gotchas

- `./bf` refuses any UID other than `1000` and requires `docker` plus `openssl`.
- Every feature page below lists the exact evidence files and failure modes checked by `verify.py`.
