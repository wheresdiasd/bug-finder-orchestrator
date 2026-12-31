# Run Bug Report (`./bf run` with a real bug)

## Sub-features

- Stage 1 (`extract_intent`) summarizes the bug report and sets `proceed_to_stage2: true`.
- Stage 2 (`reproduce`) builds a `CheckPlan` validated against `feature_map.md` and runs Playwright in a sandbox container over the `runner` Unix socket.
- Stage 2 (`classify`) judges the failed browser step as `same_problem` with a code-bug `TriageTag`.
- Stage 2 (`investigate`) runs read-only Deep Agents tools over `/repo` and verifies every `CodeQuote` against the actual source file.
- The bug finder prints one `FinishedRun` line. The `recorder` container saves it as `var/records/<run ID>.json` and prints the same JSON as before (`run_id`, `stage1`, `stage2`). JSONL lifecycle plus `usage` events go to `var/logs/`.

## How to get to it (user POV)

```bash
./bf run "I clicked Join the waitlist and nothing happened."
```

Stdout is a JSON object with `stage2.problem_seen: true`, `stage2.stop_reason: null`, and `stage2.suspected_files` naming the broken file.

## Driving it with verify.py

- Free mode (`verify.py run`): mounts `scripts/scripted_ai.py` read-only with a throwaway self-signed mTLS cert and drives the planted bug in `fixtures/mini-site/app.js`. Asserts `problem_seen: true`, `stop_reason: null`, `app.js` in `suspected_files`, a logged `usage` event, and one saved record with ending `tested`, 4 steps and evidence files.
- Negative control (`verify.py run --break-plan`): sets `BF_SCRIPTED_BREAK_PLAN=1` so the scripted plan checks visible elements instead of clicking `join-btn`. The browser passes (`problem_seen: false`, `stop_reason: "problem_not_seen"`), causing `verify.py` to fail and exit `1`.
- Paid mode (`verify.py paid --mode full`): runs the real AI against `test/waitlist-header-click` with a 600s timeout, asserting `problem_seen: true`, `stop_reason: null`, and `src/JourneyNavigation.tsx` in `suspected_files`.

## Gotchas

- `docker compose run` must keep `-T` (already set in `./bf`) so non-TTY invocations do not hang or corrupt JSON stdout.
- Each failing `see` assertion waits up to 10s (`_CHECK_TIMEOUT_MS`), which is the dominant wall-clock limiter in free scripted `--repeat` runs.
- `origin/main` outputs `stage2.problem_seen`, `stage2.stop_reason`, and `stage2.suspected_files` (not older field names).
