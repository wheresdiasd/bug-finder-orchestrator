# How the bug finder is tested

The bug finder mixes plain code with AI, so one kind of test is not enough. Code gives the same answer every time, so ordinary tests can prove it right. An AI can answer the same question differently each time, so we measure how often it is right.

| Kind | Question it answers | Real AI | Real browser | Costs money | Runs on GitHub |
|---|---|---|---|---|---|
| [Tests](#tests) | Does our code do what it should, and are the safety limits still there? | No | One test | No | Yes |
| [Prompt checks](#prompt-checks) | Does one prompt give the right answer? | Yes | No | **Yes** | No |
| [Stress test](#stress-test) | Does the whole app give the right answer? | Yes | Yes | **Yes** | No |
| [Verification skills](#verification-skills) | Is one part of the project still in order? | One skill | One skill | One skill | Partly |

## What to run

| You changed | Run |
|---|---|
| Any code | `uv run pytest -q`, `uv run ruff check src tests prompt_checks` and `uv run mypy` |
| A prompt or a model | Also the [prompt checks](#prompt-checks) for that prompt |
| A model name in `config/models.env` or `models.py` | Also `verify-model-presets` |
| The Playwright version or the sandbox Dockerfile | Also `verify-playwright-alignment` |
| Documentation | `verify-docs-sync` |

Before you open a pull request, also run `pr-human-review`.

## Tests

The tests are in `tests/`. They use fake AI answers, so they are free and need no keys. On 29 December 2026 there were 324, and they took about one minute.

| Area | What the tests check | Files in `tests/` |
|---|---|---|
| Steps of a run | A working page is never called a bug, a setup problem is never called a code bug, and wrong steps are corrected only once | `test_stage1.py`, `test_stage2.py`, `test_page_steps.py`, `test_failure_sorting.py`, `test_feature_map.py`, `test_investigate_boundaries.py` |
| Safety limits | The containers keep their limits, hostile scripts and files are refused, and the sandbox never uses the orchestrator's code | `test_protections.py`, `test_container_safety.py`, `test_docker_runner.py`, `test_package_boundaries.py`, `test_cleanup_docker.py` |
| Keys and logs | A missing key stops the run, no key reaches the event log, and each run records its AI usage | `test_keys.py`, `test_redaction.py`, `test_usage.py` |
| Models and prompts | Each AI task gets the right model, prompt versions are valid, and the prompt checks mark answers correctly | `test_models.py`, `test_prompts.py`, `test_prompt_checks.py` |
| Browser evidence | A failed step leaves the right line, page details and network errors | `test_sandbox_evidence.py`, `test_repro_runner.py` |
| Review tool | The scan finds sensitive changes and never prints a secret | `test_pr_human_review.py` |

Most are unit tests: they check one part with everything around it replaced. Two files use the real thing:

- One test in `test_repro_runner.py` opens the [demo shop](#the-demo-shop) in a real browser. It does not use Docker.
- `test_cleanup_docker.py` starts real containers, with small stand-ins for the website and the browser. It is skipped on a computer without Docker, but never on GitHub.

If a test in `test_protections.py` or `test_container_safety.py` fails, a change may have weakened a safety limit. Fix the change, not the test.

### The demo shop

`demo_app/` is a tiny checkout page with one feature, a promo code box. It exists only for testing, and it has a bug on purpose. `SAVE20` should take 20% off $100.00 and show $80.00. Instead, the server divides by zero, so the total stays at $100.00.

Because we know the bug and its file, `server.py`, we can check the bug finder against a certain answer:

- `test_repro_runner.py` types `SAVE20` in a real browser and checks that the failure is recorded properly.
- Eight prompt checks ask the AI to plan steps for the shop or to find the bug in its code.
- Three cases of the stress test use it.

Do not fix the bug, because these checks depend on it.

## Prompt checks

The bug finder has four prompts, one for each AI task. A prompt check sends saved cases to a real model, and plain code compares each answer with the expected one. No AI marks the answers.

| Prompt | Cases | An answer is right when |
|---|---|---|
| `extract_bug_intent` | 13 | It tells bug reports from other messages, and does not guess what the report left out |
| `plan_page_steps` | 5 | The plan can run and uses the right elements, or says that the feature cannot be tested |
| `classify_bug_diagnosis` | 35 | It says correctly whether the failed step is the reported bug, and what kind of problem it is |
| `investigate_codebase` | 3 | The first file it names is the one with the mistake |

The cases are in `prompt_checks/datasets/`. In `classify_bug_diagnosis`, 20 of the 35 cases are pairs: two nearly equal cases, of which only one shows the reported bug. A prompt that always says "yes" therefore fails half of them.

The command ends with 0 even when cases fail, so read the report. [Scripts](https://github.com/wheresdiasd/bug-finder-orchestrator/wiki/Scripts#prompt-checks) has the commands and explains the cost.

## Stress test

The stress test sends whole bug reports through the whole app, with real models and a real browser. We know the right answer to each report. The worst mistake is a **false bug**, when the app reports a bug that is not there, so those are counted separately.

[Evaluation](https://github.com/wheresdiasd/bug-finder-orchestrator/wiki/Evaluation) has the cases, the latest score and the commands. The code is not in this repository yet.

## Verification skills

A skill is a folder with instructions that an AI coding agent follows, usually with a script. You can also run the scripts yourself.

| Skill | What it checks | Costs money |
|---|---|---|
| [`verify-docs-sync`](../.agents/skills/verify-docs-sync/SKILL.md) | Links between files, old names and em dashes in the documentation | No |
| [`verify-model-presets`](../.agents/skills/verify-model-presets/SKILL.md) | The model names in the settings exist and are not retired | No |
| [`verify-mypy-ci`](../.agents/skills/verify-mypy-ci/SKILL.md) | The type check works, and really fails on a wrong type | No |
| [`verify-playwright-alignment`](../.agents/skills/verify-playwright-alignment/SKILL.md) | The sandbox image has the same Playwright version as `uv.lock`, and its browser starts in a locked-down container | No |
| [`container-prompt-eval`](../.agents/skills/container-prompt-eval/SKILL.md) | Runs the prompt checks inside the container, once or many times, to show how much the answers vary | **Yes** |
| [`pr-human-review`](../.claude/skills/pr-human-review/SKILL.md) | Lists the sensitive changes that a person must review | No |

`verify-bug-finder` checks that the whole app starts, tests, stops and cleans up in Docker. Like the stress test, it is not in this repository yet.

## What GitHub checks

On every pull request, and after every merge to `main`, GitHub runs the style check, the type check, a scan for dependencies with known security problems, and all the tests. On a pull request, it also checks that the description names every sensitive file. No check on GitHub calls a real AI model.

## What is not tested

- **AI answers are not checked automatically.** A worse prompt can pass every check on GitHub. Somebody must run the prompt checks.
- **No automatic test runs the whole app.** Only the stress test does that, and a person starts it.
- **Two prompts have few cases.** All 8 cases for planning steps and finding code use the demo shop.
- **Only two websites are covered:** the landing page and the demo shop. Good results there do not prove that other websites work.
- **We do not measure how much of the code the tests reach.**
