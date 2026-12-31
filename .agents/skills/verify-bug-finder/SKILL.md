---
name: verify-bug-finder
description: Drive the real containerized bug finder end to end in free scripted mode or opt-in paid mode, capture persistent evidence in var/verify/<ts>/, and verify zero leftover Docker resources.
---

# Verify Bug Finder

| Mode | Command | Cost | Website | AI and Google keys |
|---|---|---|---|---|
| Check prerequisites | `python3 .agents/skills/verify-bug-finder/scripts/verify.py doctor` | Free | None | Skipped (use `--paid` to check them) |
| Free end-to-end | `python3 .agents/skills/verify-bug-finder/scripts/verify.py run` | Free | `fixtures/mini-site/` | Skipped (uses `scripted_ai.py` and throwaway self-signed mTLS cert) |
| Negative control | `python3 .agents/skills/verify-bug-finder/scripts/verify.py run --break-plan` | Free | `fixtures/mini-site/` | Skipped; expects exit `1` with `negative_control_verified: true` (`2` on unexpected pass/failure) |
| Paid micro | `python3 .agents/skills/verify-bug-finder/scripts/verify.py paid --mode micro [--site-repo PATH]` | ~$0.001 | `fixtures/mini-site/` (or `test/waitlist-header-click` with `--site-repo`) | Real Stage 1 AI call and `$BF_IDENTITY_DIR` |
| Paid full | `python3 .agents/skills/verify-bug-finder/scripts/verify.py paid --mode full` | ~$0.06 | `test/waitlist-header-click` | Real Stage 1 + Stage 2 AI calls and `$BF_IDENTITY_DIR` |

Free mode exercises the real `./bf` CLI, Docker Compose topology, `runner` socket, Playwright sandbox container, Node website container, Stage 1 and Stage 2 gates, and Deep Agents read-only repo inspection. **What free mode skips:** real AI model API calls and real Google Secret Manager credentials (`$HOME/.config/bug-finder-identity`). Use `paid` only when you explicitly want to spend credits to verify live model calls and real key loading.

## Launch

Run everything from the repository root using `scripts/verify.py`. The script copies the repository into an isolated temporary folder under `var/verify/<ts>/` so its Docker Compose project (`bug-finder-<hash>`) and images never collide with another checkout.

See [features/README.md](features/README.md) for the user-visible workflows this skill drives.

## Doctor

Check prerequisites without starting containers or spending money:

```bash
python3 .agents/skills/verify-bug-finder/scripts/verify.py doctor
```

Check prerequisites for paid mode too (verifies readable files in `$BF_IDENTITY_DIR`, defaulting to `$HOME/.config/bug-finder-identity`, and branch `test/waitlist-header-click` in the website repository):

```bash
python3 .agents/skills/verify-bug-finder/scripts/verify.py doctor --paid [--site-repo PATH]
```

Exit code `0` means ready; exit code `2` lists every blocker found.

## Drive

### Free scripted mode (default)

```bash
python3 .agents/skills/verify-bug-finder/scripts/verify.py run
```

This builds the real images, initializes a temporary git repo from `fixtures/mini-site/` on branch `main`, generates a throwaway self-signed mTLS cert in a temp directory, and runs `./bf run` through a temporary Compose override mounting `scripts/scripted_ai.py` read-only (`LANGSMITH_TRACING=false`, `PYTHONPATH=/app`).

Each iteration drives two cases:
- **Planted bug:** `"I clicked Join the waitlist and nothing happened."` against `fixtures/mini-site/` (`app.js` leaves `join-dialog` hidden when `join-btn` is clicked). Expects `stage2.problem_seen: true`, a failed `join-dialog` step in `stage2.tried`, `stage2.stop_reason: null`, and `app.js` in `stage2.suspected_files`.
- **Non-bug:** `"Hello, what is the weather today?"`. Expects Stage 1 to stop with `proceed_to_stage2: false`, `status: "not_a_bug"`, and no `stage2` key.

Repeat and negative control flags:
- `--repeat N`: repeats the pair `N` times and prints median, min, max, spread, and observed limiter.
- `--break-plan`: sets `BF_SCRIPTED_BREAK_PLAN=1` so the scripted plan checks visible elements without clicking `join-btn`. Expects exit `1` specifically with `negative_control_verified: true` in `report.json` (only the 3 bug-detection checks fail with `problem_not_seen`, and all other checks including cleanup pass). Any unexpected pass, build/start error, or cleanup leak exits `2` with `negative_control_verified: false`.

### Opt-in paid mode

Paid runs use real Google credentials from `$BF_IDENTITY_DIR` (default `$HOME/.config/bug-finder-identity`), enforce a 600s timeout, always run `./bf stop` in `finally`, and print exact per-model token counts and USD cost:

```bash
python3 .agents/skills/verify-bug-finder/scripts/verify.py paid --mode micro [--site-repo PATH]
python3 .agents/skills/verify-bug-finder/scripts/verify.py paid --mode full [--site-repo PATH]
```

- `--mode micro`: sends `"Hello, what is the weather today?"` so Stage 1 stops immediately (~$0.001). Uses `fixtures/mini-site/` by default, or branch `test/waitlist-header-click` in `--site-repo` when explicitly given.
- `--mode full`: sends `"I clicked Join the waitlist and nothing happened."` against `test/waitlist-header-click` (~$0.06), asserting `stage2.problem_seen: true`, `stage2.stop_reason: null`, and `src/JourneyNavigation.tsx` in `stage2.suspected_files`.

## Evidence

Every `run` and `paid` invocation preserves its raw evidence in `var/verify/<ts>/` even after cleanup removes the temporary repo copy and containers:

- `report.json`: pass/fail counts, per-check results, commit SHA, `dirty` working tree flag, `negative_control_verified` (when `--break-plan` is set), timings, `records_found` (`var/records` file count, `0` on baseline), and cost.
- `bug-answer.json`, `non-bug-answer.json` (free) or `answer.json` (paid): raw stdout JSON from `./bf run`.
- `usage.json`: recorded per-model token usage extracted from the JSONL event log.
- `logs/`: copied `var/logs/` JSONL event logs.
- `runs/`: copied `var/runs/` Playwright scripts, screenshots, and page evidence.
- `records/`: copied `var/records/` run records. Each copy uses its own `BF_CUSTOMER_DIR` holding `verify-customer`.
- `docker-events.log`: filtered container lifecycle events (`create`, `start`, `die`, `destroy`) for this run.
- `*-bf.log`: full stdout/stderr of `./bf build`, `./bf start`, and `./bf stop`.

## Cleanup

Cleanup runs unconditionally inside `finally`, including on exceptions, timeouts, `SIGTERM`, and `SIGHUP`:

1. Copies `var/logs`, `var/runs` and `var/records` into `var/verify/<ts>/` and counts `var/records` files.
2. Runs `./bf stop` and force-removes any remaining containers, browser sandboxes, networks, or volumes matching the run's Compose project label.
3. Removes only the temporary Docker image tags created by this run (including the exact `bug-finder-website:<tag>` built for this copy).
4. Deletes the temporary repo copy while leaving `var/verify/<ts>/` intact.
5. Asserts zero leftover containers, volumes, or networks (`nothing is left after the clean-up`).

## Helpers

| File | Role |
|---|---|
| [scripts/verify.py](scripts/verify.py) | CLI driver (`doctor`, `run`, `paid`), cost calculator, leak checker, and evidence saver |
| [scripts/scripted_ai.py](scripts/scripted_ai.py) | Deterministic LangChain model stub mounted read-only in free mode; skips `load_keys()` |
| [fixtures/mini-site/feature_map.md](fixtures/mini-site/feature_map.md) | Zero-dependency Node site fixture compatible with `docker/website/Dockerfile` |
| [features/README.md](features/README.md) | Per-feature walkthroughs and gotchas |
