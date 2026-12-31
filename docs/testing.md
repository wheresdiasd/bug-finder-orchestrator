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
- [`verify-bug-finder`](../.agents/skills/verify-bug-finder/SKILL.md) drives the containerized bug finder end to end in free scripted mode or opt-in paid mode, saves evidence, and checks for leftover Docker resources.
- [`container-prompt-eval`](../.agents/skills/container-prompt-eval/SKILL.md) repeats the prompt checks to show how much the AI's answers vary. It costs money.
- [`pr-human-review`](../.claude/skills/pr-human-review/SKILL.md) lists the risky changes in a pull request that a person should look at.

## What we don't cover

- GitHub never asks the real AI, so a worse prompt can still pass there.
- The stress test only covers two websites.
