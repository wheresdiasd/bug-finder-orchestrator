# Bug finder tests and checks

The bug finder has three kinds of test.

| Kind | What it tests | When to run it | AI model | Cost | On GitHub |
|---|---|---|---|---|---|
| [Tests](#tests) | The code and the safety limits | After every code change | Fake | Free | Yes |
| [Prompt checks](#prompt-checks) | One prompt at a time | After you change a prompt or a model | Real | **Paid** | No |
| [Stress test](#stress-test) | The whole app in a real browser | When you want a new score | Real | **Paid** | No |

[Verification skills](#verification-skills) check single parts of the project, such as the documentation.

## Tests

**Why they exist.** A code change can break a step of a run or remove a safety limit, and nobody may notice. The tests help you find the problem before the change reaches `main`. They use fake AI answers, so they are free and give the same result every time.

This command runs all the tests in about one minute:

```bash
uv run pytest -q
```

| Area | Why these tests exist | Files in `tests/` |
|---|---|---|
| Steps of a run | To stop the app from calling a working page a bug, or a setup problem a code bug | `test_stage1.py`, `test_stage2.py`, `test_page_steps.py`, `test_failure_sorting.py`, `test_feature_map.py`, `test_investigate_boundaries.py` |
| Safety limits | The app runs scripts that an AI wrote. These tests check that the containers stay locked down and that dangerous scripts are refused | `test_protections.py`, `test_container_safety.py`, `test_docker_runner.py`, `test_package_boundaries.py`, `test_cleanup_docker.py` |
| Keys and logs | To stop a run that has no key, keep keys out of the event log, and record the AI usage of each run | `test_keys.py`, `test_redaction.py`, `test_usage.py` |
| Models and prompts | To check that each AI task gets the right model and a valid prompt, and that the prompt checks mark answers correctly | `test_models.py`, `test_prompts.py`, `test_prompt_checks.py` |
| Browser evidence | The app decides from what the browser recorded. These tests check that a failed step records the right line, page details, and network errors | `test_sandbox_evidence.py`, `test_repro_runner.py` |
| Pull request scan | To check that the scan finds sensitive changes and never prints a secret | `test_pr_human_review.py` |

One test in `test_repro_runner.py` opens a real browser. The tests in `test_cleanup_docker.py` start real containers, and pytest skips them on a computer without Docker.

A failed safety test can mean that a change weakened a limit. Do not edit the test only to make it pass.

## Demo shop

**Why it exists.** To test a bug finder, you need a bug with a known cause. The demo shop has one, so a check can compare the app's answer with the right answer.

`demo_app/` is a small checkout page. It has a planted bug. The code `SAVE20` should lower the total from $100.00 to $80.00, but `server.py` divides by zero and the total does not change.

**Do not fix the planted bug.** These checks need it:

- The browser test in `test_repro_runner.py`
- The prompt checks for `plan_page_steps` and `investigate_codebase`
- Three cases in the stress test

## Prompt checks

**Why they exist.** The tests use fake AI answers, so they cannot show whether a prompt works. A small change to a prompt or a model can make the real answers worse. The prompt checks show which prompt got worse.

A prompt check sends saved cases to a real model. Code then compares each answer with the expected answer.

| Prompt | Cases | Why it is checked | A right answer |
|---|---|---|---|
| `extract_bug_intent` | 13 | A misread report sends the whole run after the wrong problem | Tells a bug report from another kind of message |
| `plan_page_steps` | 5 | Wrong steps test the wrong thing | Gives steps that can run, or says that the feature cannot be tested |
| `classify_bug_diagnosis` | 35 | A wrong decision here reports a bug that is not there, or misses a real one | Says whether the failed step is the reported bug |
| `investigate_codebase` | 3 | A wrong file sends the developer to the wrong code | Names the file with the mistake first |

To count the cases again, run `wc -l prompt_checks/datasets/*.jsonl`.

The wiki has the [commands and the costs of the prompt checks](https://github.com/wheresdiasd/bug-finder-orchestrator/wiki/Scripts#prompt-checks).

## Stress test

**Why it exists.** Each part can work alone while the whole app still gives a wrong answer. The stress test measures how often the final answer is right. It counts false bugs separately, because a false bug sends a developer after a problem that does not exist.

The stress test sends bug reports through the whole app and compares each result with a known answer. Its code is not in this repository yet. The wiki has the [cases, the score, and the commands of the stress test](https://github.com/wheresdiasd/bug-finder-orchestrator/wiki/Evaluation).

## Verification skills

**Why they exist.** Some problems are outside the tests, such as a broken link in the documentation or a retired model name. Each skill gives an AI coding agent the steps to check for one of these problems.

| Skill | Why it exists | When to use it | Cost |
|---|---|---|---|
| [`verify-docs-sync`](../.agents/skills/verify-docs-sync/SKILL.md) | Links break and old names stay behind when files move | After you change the documentation | Free |
| [`verify-model-presets`](../.agents/skills/verify-model-presets/SKILL.md) | A run fails if its model name is wrong or retired | After you change a model name | Free |
| [`verify-mypy-ci`](../.agents/skills/verify-mypy-ci/SKILL.md) | A type check with wrong settings can pass and check nothing | After you change the type check | Free |
| [`verify-playwright-alignment`](../.agents/skills/verify-playwright-alignment/SKILL.md) | The browser may not start if the sandbox image and `uv.lock` have different Playwright versions | After you change the Playwright version or the sandbox image | Free |
| [`container-prompt-eval`](../.agents/skills/container-prompt-eval/SKILL.md) | AI answers vary, so one run of the prompt checks proves little | When you want to run the prompt checks many times | **Paid** |
| [`pr-human-review`](../.claude/skills/pr-human-review/SKILL.md) | A person must see each sensitive change before the merge | Before you open a pull request | Free |

## What is not tested

- GitHub does not check real AI answers. A worse prompt can pass every check there.
- No automatic test runs the whole app.
- The checks cover two websites, the landing page and the demo shop.
