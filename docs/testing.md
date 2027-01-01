# How we test the bug finder

The bug finder is part code and part AI. The code is deterministic, so we test it. The AI is not, so we score it.

## Testing the code

```bash
uv run pytest -q
```

The tests are free, take about a minute, and run on every pull request. Model calls are mocked, so they only tell you about our code.

**Unit tests** check one piece at a time.

- Example: a step fails and the page says "Missing API key". The code must call that a setup problem, not a bug.

**Integration tests** check that the pieces work together. The mocked model answers in the format our code expects from the real one. Whether the real one gives good answers is for the [prompt checks](#scoring-the-ai).

- Example: the mocked model plans the steps and the mocked browser says they all worked. The run must end with "problem not seen", without calling the model again.

**Safety tests** check that nobody has loosened the limits on what the app can reach. If one fails, fix your change, not the test.

- Example: someone gives the container that holds the keys control of Docker too. The test fails.

**Type tests** check that the type check still catches the mistakes it is there for. The type check, `uv run mypy`, reads the code without running it and rejects a value of the wrong kind. Each type test in `tests/test_type_contracts.py` is a small program with a wrong line. If mypy accepts that line, the test fails. [contracts.md](contracts.md) lists what the types promise and what they do not.

- Example: code gives the gate the AI's answer about the code before our code has checked the quoted lines. mypy must reject that line.

**Browser and Docker tests** use a real browser and real containers. A mocked browser only does what we tell it to, so it can't show that the real one opens the page, clicks, and saves a screenshot. They can fail on a slow computer, so try again first.

- Browser example: a real browser types `SAVE20` in the [demo shop](#demo-shop). The total must become $80 but doesn't, so the failure must be saved with a screenshot and the server error.
- Docker example: two bug finders run on one computer and one stops. The other one's check must keep running.

**Local run-record tests** (`tests/test_records_local.py`) check the full persistence boundary without Docker or paid AI calls:

- `stdout_for_one_answer()` isolating stray Python `print`, raw fd 1 writes, and child stdout to stderr while emitting one `FinishedRun` line (`--emit-finished-run`).
- `save.py` rejecting malformed, oversized (`MAX_RECORD_BYTES`), duplicate-key, wrong-`run_id`, and unstorable lines as `NoAnswer`, skipping symlinks and FIFOs in `list_files()`, and writing `<run_id>.json` atomically via `<run_id>.part` without overwriting existing records.
- `outcome_for_db()` covering every ending kind (`stopped_after_reading`, `tested`, `crashed`, `no_answer`).
- `./bf start` and `./bf run` handling `var/current-site.json`, valid `$BF_CUSTOMER_DIR/customer` pass-through, recorder exit codes (`0`, `2`, `3`), and the 4 MiB output cap. Missing or invalid `$BF_CUSTOMER_DIR/customer` preflight rejections are tested in `tests/test_protections.py` (`test_launcher_stops_without_a_customer_name`).

## End-to-end containerized verification

`.agents/skills/verify-bug-finder/scripts/verify.py` drives the real `./bf` CLI and Docker Compose stack (`bug-finder`, `recorder`, `runner`, `website`, `sandbox`) in an isolated temporary copy of the repository under `var/verify/<ts>/`, using its own `BF_CUSTOMER_DIR` (`verify-customer`). After cleanup, `left_behind()` asserts zero leftover Docker containers, browser sandboxes, networks, and volumes; `_cleanup_created_images()` removes temporary images created during the run separately (without a leftover assertion).

| Mode | Command | Cost | What it checks |
| --- | --- | --- | --- |
| Prerequisites | `python3 .agents/skills/verify-bug-finder/scripts/verify.py doctor` | Free | Docker, UID 1000, `openssl`, fixtures, memory, and disk (add `--paid` to also check `$BF_IDENTITY_DIR` and the website branch) |
| Free end-to-end | `python3 .agents/skills/verify-bug-finder/scripts/verify.py run` | Free | Runs planted bug + non-bug against `fixtures/mini-site/` using `scripted_ai.py` and a throwaway self-signed cert; checks answers, saved `var/records/<run_id>.json`, and clean teardown |
| Negative control | `python3 .agents/skills/verify-bug-finder/scripts/verify.py run --break-plan` | Free | Sets `BF_SCRIPTED_BREAK_PLAN=1` so the scripted plan misses the planted bug (`problem_not_seen`). `check_negative_control` expects exit `1` with `negative_control_verified: true` when only the 3 planted-bug checks fail (unexpected pass or failure exits `2`). Pre-existing mismatch on `main`: the broken plan records 3 steps (`extract_intent`, `reproduce`, `classify`) because `investigate` is skipped, while `verify.py` currently passes `steps=range(4, 5)` on the planted-bug record check, adding a 4th failure (`UNEXPECTED FAILURE`, exit `2`) |
| Repeat timing | `python3 .agents/skills/verify-bug-finder/scripts/verify.py run --repeat 3` | Free | Repeats the free pair `N` times and reports median, min, max, spread, and observed limiter |
| Paid micro | `python3 .agents/skills/verify-bug-finder/scripts/verify.py paid --mode micro` | ~$0.001 | Opt-in live Stage 1 check on a non-bug report with real `$BF_IDENTITY_DIR` credentials |
| Paid full | `python3 .agents/skills/verify-bug-finder/scripts/verify.py paid --mode full` | ~$0.06 | Opt-in live Stage 1 + Stage 2 check against `test/waitlist-header-click` with real `$BF_IDENTITY_DIR`, printing per-model tokens and USD cost |

Free mode runs the Compose stack (`bug-finder`, `recorder`, `runner`, `website`, `sandbox`) and record checks with scripted AI answers and a throwaway self-signed certificate; `paid` mode runs real AI calls and `$BF_IDENTITY_DIR` credentials (`micro` runs Stage 1 only; `full` runs Stage 1 and Stage 2). Every `run` and `paid` invocation keeps its evidence (`report.json`, answers, `usage.json`, `logs/`, `runs/`, `records/`, and `docker-events.log`) in `var/verify/<ts>/`.

## Scoring the AI

Here we ask the real AI questions we already know the answers to, and count how many it gets right. This costs money, so we start it by hand. One wrong answer can be bad luck, so compare several runs.

- **Prompt checks** score each of the AI's four jobs alone: reading the report, planning the steps, judging a failure, and finding the code. Run them when you change a prompt or a model. [Commands and costs](https://github.com/wheresdiasd/bug-finder-orchestrator/wiki/Scripts#prompt-checks)
- **The stress test** scores the whole app, from bug report to final answer. The worst mistake is reporting a bug that isn't there, so we count those separately. Its code is not in this repository yet. [Cases, score and commands](https://github.com/wheresdiasd/bug-finder-orchestrator/wiki/Evaluation)

## Demo shop

`demo_app/` is a tiny shop with a bug we put there on purpose: the promo code `SAVE20` should take 20% off, but the total never changes. Don't fix it. We use the shop to test four parts of the bug finder. All but the browser one call the real AI, so they spend credits:

- **Planning the steps:** does the AI plan to enter the code, apply it, and check the total? Asked about something the shop doesn't have, does it say so?
- **Trying them in the browser (free):** is the failure caught and saved?
- **Finding the code:** does the AI name `server.py`, where the bug is?
- **The whole run:** does a bug report about the shop end with the right answer?

## Skills that check the rest

An AI coding agent can run these for you:

- [`verify-docs-sync`](../.agents/skills/verify-docs-sync/SKILL.md) finds broken links in every page, and names that are not in the code. The tests run it too.
- [`verify-model-presets`](../.agents/skills/verify-model-presets/SKILL.md) finds AI model names that are wrong or retired. The tests run it too.
- [`verify-playwright-alignment`](../.agents/skills/verify-playwright-alignment/SKILL.md) makes sure the browser and the code that drives it have matching versions.
- [`verify-bug-finder`](../.agents/skills/verify-bug-finder/SKILL.md) drives the containerized bug finder end to end via `.agents/skills/verify-bug-finder/scripts/verify.py` (see [End-to-end containerized verification](#end-to-end-containerized-verification)).
- [`container-prompt-eval`](../.agents/skills/container-prompt-eval/SKILL.md) repeats the prompt checks to show how much the AI's answers vary. It costs money.
- [`pr-human-review`](../.claude/skills/pr-human-review/SKILL.md) lists the risky changes in a pull request that a person should look at.

## What we don't cover

- GitHub never asks the real AI, so a worse prompt can still pass there.
- The stress test only covers two websites.
