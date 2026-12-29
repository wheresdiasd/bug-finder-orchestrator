# Bug finder tests and checks

The bug finder reads a bug report, tries it in a real browser, and finds the faulty code. AI plans and judges. Code does the rest.

| Check | Tests | AI | Run | Cost |
|---|---|---|---|---|
| [Tests](#tests) | Our code | Fake | Every code change | Free |
| [Prompt checks](#prompt-checks) | One AI task | Real | Prompt or model change | **Paid** |
| [Stress test](#stress-test) | Whole app | Real | New score needed | **Paid** |
| [Verification skills](#verification-skills) | Docs, versions, settings | Mostly none | See list | Free, except one |

GitHub runs the tests on every pull request. Never the paid checks.

## Deterministic and non-deterministic

Code: deterministic. AI: not.

- **Test fails:** something broke. Fix before merge. Browser or Docker test: rerun first, may be a slow computer.
- **Prompt check or stress test fails:** maybe chance. Rerun, count right answers.

## Tests

```bash
uv run pytest -q
```

About one minute.

| Type | Purpose | Example |
|---|---|---|
| Unit | One part works alone | Secret keys never reach the log |
| Integration | Parts work together | Working page never reported as a bug |
| Project rules | Safety limits stay on | No container has both the keys and control of Docker |
| Browser and Docker | Works outside fakes | Real browser hits the demo shop bug |

Project rule fails: a safety limit may be weaker. Fix the change, not the test.

## Demo shop

Small fake shop, one bug on purpose. Code `SAVE20` should cut $100 to $80. Total stays $100.

Known bug, known answer: shows whether the bug finder is right. **Do not fix it.** Tests, prompt checks and the stress test need it.

## Prompt checks

Saved questions, known answers, real AI. Code marks the answers. Shows which AI task got worse.

| AI task | Cases | Right answer |
|---|---|---|
| Read the report | 13 | Bug report or not |
| Plan the steps | 5 | Steps that can run, or "cannot test" |
| Judge the failure | 35 | Reported bug or not |
| Find the code | 3 | Right file first |

Failed cases do not stop the command. Read the report. [Commands and costs](https://github.com/wheresdiasd/bug-finder-orchestrator/wiki/Scripts#prompt-checks).

## Stress test

Bug reports with known answers, sent through the whole app. Score: how many right. False bugs counted apart, because they waste a developer's time.

Code not in this repository yet. [Cases, score and commands](https://github.com/wheresdiasd/bug-finder-orchestrator/wiki/Evaluation).

## Verification skills

Instructions an AI coding agent follows.

| Skill | Use after | Finds |
|---|---|---|
| [`verify-docs-sync`](../.agents/skills/verify-docs-sync/SKILL.md) | Docs change | Broken links, old names |
| [`verify-model-presets`](../.agents/skills/verify-model-presets/SKILL.md) | AI model change | Wrong or retired model names |
| [`verify-mypy-ci`](../.agents/skills/verify-mypy-ci/SKILL.md) | Type check change | Type check that misses errors |
| [`verify-playwright-alignment`](../.agents/skills/verify-playwright-alignment/SKILL.md) | Browser tool update | Mismatched versions |
| [`container-prompt-eval`](../.agents/skills/container-prompt-eval/SKILL.md) | Prompt change. **Paid** | How much AI answers vary |
| [`pr-human-review`](../.claude/skills/pr-human-review/SKILL.md) | Any change, before a pull request | Risky changes a person must check |

## Not tested

- Real AI answers on GitHub. A worse prompt can pass.
- Whole app, automatically. Stress test is started by hand.
- Other websites. Stress test covers two.
