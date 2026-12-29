# Bug finder tests and checks

The bug finder has three kinds of test.

| Kind | What it tests | When to run it | AI model | Cost | On GitHub |
|---|---|---|---|---|---|
| [Tests](#tests) | The code and the safety limits | After every code change | Fake | Free | Yes |
| [Prompt checks](#prompt-checks) | One prompt at a time | After you change a prompt or a model | Real | **Paid** | No |
| [Stress test](#stress-test) | The whole app in a real browser | When you want a new score | Real | **Paid** | No |

[Verification skills](#verification-skills) check single parts of the project, such as the documentation.

## Tests

This command runs all the tests in about one minute:

```bash
uv run pytest -q
```

| Area | Files in `tests/` |
|---|---|
| Steps of a run | `test_stage1.py`, `test_stage2.py`, `test_page_steps.py`, `test_failure_sorting.py`, `test_feature_map.py`, `test_investigate_boundaries.py` |
| Safety limits | `test_protections.py`, `test_container_safety.py`, `test_docker_runner.py`, `test_package_boundaries.py`, `test_cleanup_docker.py` |
| Keys and logs | `test_keys.py`, `test_redaction.py`, `test_usage.py` |
| Models and prompts | `test_models.py`, `test_prompts.py`, `test_prompt_checks.py` |
| Browser evidence | `test_sandbox_evidence.py`, `test_repro_runner.py` |
| Pull request scan | `test_pr_human_review.py` |

One test in `test_repro_runner.py` opens a real browser. The tests in `test_cleanup_docker.py` start real containers, and pytest skips them on a computer without Docker.

A failed safety test can mean that a change weakened a limit. Do not edit the test only to make it pass.

## Demo shop

`demo_app/` is a small checkout page for testing. It has a planted bug. The code `SAVE20` should lower the total from $100.00 to $80.00, but `server.py` divides by zero and the total does not change.

**Do not fix the planted bug.** These checks need it:

- The browser test in `test_repro_runner.py`
- The prompt checks for `plan_page_steps` and `investigate_codebase`
- Three cases in the stress test

## Prompt checks

A prompt check sends saved cases to a real model. Code then compares each answer with the expected answer.

| Prompt | Cases | A right answer |
|---|---|---|
| `extract_bug_intent` | 13 | Tells a bug report from another kind of message |
| `plan_page_steps` | 5 | Gives steps that can run, or says that the feature cannot be tested |
| `classify_bug_diagnosis` | 35 | Says whether the failed step is the reported bug |
| `investigate_codebase` | 3 | Names the file with the mistake first |

To count the cases again, run `wc -l prompt_checks/datasets/*.jsonl`.

The wiki has the [commands and the costs of the prompt checks](https://github.com/wheresdiasd/bug-finder-orchestrator/wiki/Scripts#prompt-checks).

## Stress test

The stress test sends bug reports through the whole app and compares each result with a known answer. Its code is not in this repository yet. The wiki has the [cases, the score, and the commands of the stress test](https://github.com/wheresdiasd/bug-finder-orchestrator/wiki/Evaluation).

## Verification skills

A verification skill is a set of instructions for an AI coding agent.

| Skill | When to use it | Cost |
|---|---|---|
| [`verify-docs-sync`](../.agents/skills/verify-docs-sync/SKILL.md) | After you change the documentation | Free |
| [`verify-model-presets`](../.agents/skills/verify-model-presets/SKILL.md) | After you change a model name | Free |
| [`verify-mypy-ci`](../.agents/skills/verify-mypy-ci/SKILL.md) | After you change the type check | Free |
| [`verify-playwright-alignment`](../.agents/skills/verify-playwright-alignment/SKILL.md) | After you change the Playwright version or the sandbox image | Free |
| [`container-prompt-eval`](../.agents/skills/container-prompt-eval/SKILL.md) | When you want to run the prompt checks many times | **Paid** |
| [`pr-human-review`](../.claude/skills/pr-human-review/SKILL.md) | Before you open a pull request | Free |

## What is not tested

- GitHub does not check real AI answers. A worse prompt can pass every check there.
- No automatic test runs the whole app.
- The checks cover two websites, the landing page and the demo shop.
