# Bug finder tests and checks

| Kind | What it tests | Deterministic | When to run it | Cost |
|---|---|---|---|---|
| [Tests](#tests) | Our code and the safety limits, with fake AI answers | Yes | After every code change | Free |
| [Prompt checks](#prompt-checks) | One prompt at a time, with a real model | No | After you change a prompt or a model | **Paid** |
| [Stress test](#stress-test) | The whole app, with real models and a real browser | No | When you want a new score | **Paid** |
| [Verification skills](#verification-skills) | One thing each that the tests do not cover | Yes, except one | After the change that each skill names | Free, except one |

On every pull request, GitHub runs the tests, the style check, the type check, a dependency audit, and the human review scan.

## Deterministic and non-deterministic

Only the four prompts make a run non-deterministic. The rest is code. The [list of run steps](README.md#find-your-way-in-the-code) shows the file for each step, and whether the step is deterministic.

The split changes how you read a failure:

- **A failed test means that something is broken.** Find the cause before you merge. The exception is a browser or Docker test, which a slow computer can fail. Run that test again first.
- **A failed prompt check or stress test case may be chance.** Code marks every answer, so only the model's answer varies. Before you call a prompt better or worse, count the right answers over several runs. The `container-prompt-eval` skill does the repeated runs.
- **The prompt check command exits with 0 even when cases fail.** Read its report.

## Tests

The tests replace every model call with a fixed answer. They show what the code does with an answer, not whether a real model gives that answer.

```bash
uv run pytest -q
```

All the tests together take about one minute. Each test file says in its first line what it checks.

| Type | Files in `tests/` | What it tests here |
|---|---|---|
| Unit | Every file that is not listed below | One part alone. For example, text from a bug report cannot become code, and a key never reaches the event log |
| Integration | `test_stage1.py`, `test_stage2.py`, `test_container_safety.py`, `test_keys.py`, `test_usage.py`, `test_prompt_checks.py` | Several parts together, with a fake model, browser, Docker, and Google. For example, a page that works is never judged as a bug, and a missing key stops the start |
| Project rule | `test_protections.py`, `test_package_boundaries.py` | The settings in `compose.yaml` and the Dockerfiles, the `./bf` command, and the imports. For example, no container has both the keys and access to Docker |
| Browser and Docker | `test_repro_runner.py`, `test_cleanup_docker.py` | A real browser finds the planted bug in the [demo shop](#demo-shop). Two copies of the bug finder each delete only their own real containers |

Two types need care:

- A failed project rule test can mean that your change weakened a safety limit. Do not edit the test only to make it pass.
- `test_repro_runner.py` needs Chrome, or the Chromium from `uv run playwright install chromium`. On your computer, pytest skips `test_cleanup_docker.py` when Docker is not available. On GitHub, a missing Docker fails it.

## Demo shop

To test a bug finder, you need a bug with a known cause. `demo_app/` is a small checkout page with one planted bug. The code `SAVE20` should lower the total from $100.00 to $80.00, but `demo_app/server.py` divides by zero and the total does not change.

**Do not fix the planted bug.** These checks need it:

- The browser test in `test_repro_runner.py`
- The three prompt check cases for `investigate_codebase`
- Three cases in the stress test

## Prompt checks

The prompt checks are the evals for single prompts. After a prompt or a model changes, they show which prompt got worse. Each check sends the saved cases of one prompt to a real model, and code compares each answer with the expected one.

| Prompt | Cases | A right answer |
|---|---|---|
| `extract_bug_intent` | 13 | Tells a bug report from another kind of message |
| `plan_page_steps` | 5 | Gives steps that can run, or says that the feature cannot be tested |
| `classify_bug_diagnosis` | 35 | Says whether the failed step is the reported bug |
| `investigate_codebase` | 3 | Names the file with the mistake first |

To count the cases again, run `wc -l prompt_checks/datasets/*.jsonl`.

The wiki has the [commands and the costs of the prompt checks](https://github.com/wheresdiasd/bug-finder-orchestrator/wiki/Scripts#prompt-checks).

## Stress test

The stress test is the end-to-end eval. It sends bug reports through the whole app and compares each final answer with a known answer. The score is how often the final answer is right. False bugs are counted separately, because a false bug sends a developer after a problem that does not exist.

The code of the stress test is not in this repository yet. The wiki has the [cases, the score, and the commands of the stress test](https://github.com/wheresdiasd/bug-finder-orchestrator/wiki/Evaluation).

## Verification skills

Each skill gives an AI coding agent the steps to check one thing that the tests do not cover.

| Skill | When to use it | What it finds |
|---|---|---|
| [`verify-docs-sync`](../.agents/skills/verify-docs-sync/SKILL.md) | After you change the documentation | Broken links and old names |
| [`verify-model-presets`](../.agents/skills/verify-model-presets/SKILL.md) | After you change a model name | A wrong or retired model name that would make a run fail |
| [`verify-mypy-ci`](../.agents/skills/verify-mypy-ci/SKILL.md) | After you change the type check | A type check that passes and checks nothing |
| [`verify-playwright-alignment`](../.agents/skills/verify-playwright-alignment/SKILL.md) | After you change the Playwright version or the sandbox image | Different Playwright versions in the sandbox image and `uv.lock`. The browser may then not start |
| [`container-prompt-eval`](../.agents/skills/container-prompt-eval/SKILL.md) | When one run of the prompt checks is not enough | How much the score changes between runs |
| [`pr-human-review`](../.claude/skills/pr-human-review/SKILL.md) | Before you open a pull request | The sensitive changes that a person must see before the merge |

Only `container-prompt-eval` calls a real model, so only that skill costs money. In `pr-human-review`, a script finds the changes and the AI agent explains each one. GitHub runs that script as the human review scan.

## What is not tested

- GitHub never calls a real model, so a worse prompt can pass every check there.
- Only the stress test runs the whole app, and you start it by hand.
- The stress test covers two websites, a landing page and the demo shop.
- Every case for `plan_page_steps` and `investigate_codebase` uses the demo shop.
