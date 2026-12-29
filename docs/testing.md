# How we test the bug finder

The bug finder is part code and part AI. The code is deterministic, so we test it. The AI is not, so we score it.

## Testing the code

```bash
uv run pytest -q
```

The tests are free, take about a minute, and run on every pull request. The AI is faked, so they only tell you about our code.

- **Unit tests** check one piece at a time. For example, secret keys never end up in the logs.
- **Integration tests** check that the pieces work together. For example, a page that works is never reported as a bug.
- **Safety tests** check that nobody has loosened the limits on what the app can reach. If one fails, fix your change, not the test.
- **Browser and Docker tests** use a real browser and real containers, to catch what fakes would miss. They can fail on a slow computer, so try again first.

## Scoring the AI

Here we ask the real AI questions we already know the answers to, and count how many it gets right. This costs money, so we start it by hand. One wrong answer can be bad luck, so compare several runs.

- **Prompt checks** score each of the AI's four jobs alone: reading the report, planning the steps, judging a failure, and finding the code. Run them when you change a prompt or a model. [Commands and costs](https://github.com/wheresdiasd/bug-finder-orchestrator/wiki/Scripts#prompt-checks)
- **The stress test** scores the whole app, from bug report to final answer. The worst mistake is reporting a bug that isn't there, so we count those separately. Its code is not in this repository yet. [Cases, score and commands](https://github.com/wheresdiasd/bug-finder-orchestrator/wiki/Evaluation)

## Demo shop

`demo_app/` is a tiny shop with a bug we put there on purpose: the promo code `SAVE20` should take 20% off, but the total never changes. We know the bug, so we can tell whether the bug finder gets it right. Don't fix it.

## Skills that check the rest

An AI coding agent can run these for you:

- [`verify-docs-sync`](../.agents/skills/verify-docs-sync/SKILL.md) finds broken links in the docs.
- [`verify-model-presets`](../.agents/skills/verify-model-presets/SKILL.md) finds AI model names that are wrong or retired.
- [`verify-mypy-ci`](../.agents/skills/verify-mypy-ci/SKILL.md) makes sure the type check really catches mistakes.
- [`verify-playwright-alignment`](../.agents/skills/verify-playwright-alignment/SKILL.md) makes sure the browser and the code that drives it have matching versions.
- [`container-prompt-eval`](../.agents/skills/container-prompt-eval/SKILL.md) repeats the prompt checks to show how much the AI's answers vary. It costs money.
- [`pr-human-review`](../.claude/skills/pr-human-review/SKILL.md) lists the risky changes in a pull request that a person should look at.

## What we don't cover

- GitHub never asks the real AI, so a worse prompt can still pass there.
- The stress test only covers two websites.
