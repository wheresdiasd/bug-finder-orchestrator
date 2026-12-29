# How the bug finder is tested

Plain code gives the same answer every time, so ordinary tests can check it. AI answers can change from run to run, so we measure how often they are right.

| Kind | What it checks | Costs money | Runs on GitHub |
|---|---|---|---|
| [Tests](#tests) | Our code and the safety limits, with fake AI answers | No | Yes |
| [Prompt checks](#prompt-checks) | One prompt at a time, with a real model | **Yes** | No |
| [Stress test](#stress-test) | The whole app, with real models and a real browser | **Yes** | No |

## Tests

Run these after every code change. They take about one minute.

```bash
uv run pytest -q
```

| Area | Files in `tests/` |
|---|---|
| The steps of a run | `test_stage1.py`, `test_stage2.py`, `test_page_steps.py`, `test_failure_sorting.py`, `test_feature_map.py`, `test_investigate_boundaries.py` |
| Safety limits | `test_protections.py`, `test_container_safety.py`, `test_docker_runner.py`, `test_package_boundaries.py`, `test_cleanup_docker.py` |
| Keys and logs | `test_keys.py`, `test_redaction.py`, `test_usage.py` |
| Models and prompts | `test_models.py`, `test_prompts.py`, `test_prompt_checks.py` |
| Browser evidence | `test_sandbox_evidence.py`, `test_repro_runner.py` |
| Pull request scan | `test_pr_human_review.py` |

Most are unit tests. `test_repro_runner.py` also opens a real browser, and `test_cleanup_docker.py` starts real containers.

If a safety test fails, your change may have weakened a limit. Do not change the test just to make it pass.

### The demo shop

`demo_app/` is a small checkout page that exists only for testing. It has a bug on purpose: the code `SAVE20` should lower the total from $100.00 to $80.00, but the server divides by zero and the total stays the same.

Do not fix this bug. The browser test, eight prompt checks and three stress test cases depend on it.

## Prompt checks

Run these after you change a prompt or a model. They send saved cases to a real model, and plain code compares each answer with the expected one.

| Prompt | Cases | What a right answer does |
|---|---|---|
| `extract_bug_intent` | 13 | Tells bug reports from other messages |
| `plan_page_steps` | 5 | Plans steps that can run, or says that the feature cannot be tested |
| `classify_bug_diagnosis` | 35 | Says whether the failed step is the reported bug |
| `investigate_codebase` | 3 | Names the file with the mistake first |

The cases are in `prompt_checks/datasets/`. For the commands and costs, see [Prompt checks in the wiki](https://github.com/wheresdiasd/bug-finder-orchestrator/wiki/Scripts#prompt-checks).

## Stress test

The stress test sends reports with known answers through the whole app. [Evaluation in the wiki](https://github.com/wheresdiasd/bug-finder-orchestrator/wiki/Evaluation) has the cases, the score and the commands. Its code is not in this repository yet.

## Verification skills

These are instructions that an AI coding agent follows to check one part of the project.

| Skill | Use it when you change |
|---|---|
| [`verify-docs-sync`](../.agents/skills/verify-docs-sync/SKILL.md) | The documentation |
| [`verify-model-presets`](../.agents/skills/verify-model-presets/SKILL.md) | A model name |
| [`verify-mypy-ci`](../.agents/skills/verify-mypy-ci/SKILL.md) | The type check or its settings |
| [`verify-playwright-alignment`](../.agents/skills/verify-playwright-alignment/SKILL.md) | The Playwright version or the sandbox image |
| [`container-prompt-eval`](../.agents/skills/container-prompt-eval/SKILL.md) | A prompt, to run the prompt checks many times in containers. **Costs money** |
| [`pr-human-review`](../.claude/skills/pr-human-review/SKILL.md) | Anything, before you open a pull request |

## What is not tested

- GitHub never checks real AI answers, so a worse prompt can pass there.
- No automatic test runs the whole app. A person must start the stress test.
- Only two websites are covered: the landing page and the demo shop.
