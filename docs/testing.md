# Bug finder tests and checks

The bug finder has three kinds of test.

| Kind | What it tests | Result | When to run it | Cost | On GitHub |
|---|---|---|---|---|---|
| [Tests](#tests) | The code and the safety limits | Deterministic | After every code change | Free | Yes |
| [Prompt checks](#prompt-checks) | One prompt at a time | Non-deterministic | After you change a prompt or a model | **Paid** | No |
| [Stress test](#stress-test) | The whole app in a real browser | Non-deterministic | When you want a new score | **Paid** | No |

[Verification skills](#verification-skills) check single parts of the project, such as the documentation.

## Deterministic and non-deterministic

- **Deterministic** means that the same input gives the same result every time. Our code is deterministic.
- **Non-deterministic** means that the same input can give a different result. The answers of a real AI model are non-deterministic.

The bug finder has both, so it needs two ways of testing:

| | Deterministic | Non-deterministic |
|---|---|---|
| Parts of the app | Checking the plan, doing the steps in the browser, sorting setup problems, checking quoted lines, and deciding whether the run continues | Reading the report, planning the steps, judging a failed step, and finding the code |
| How we test them | [Tests](#tests) | [Prompt checks](#prompt-checks) and the [stress test](#stress-test) |
| What one pass means | The code does what the test checks | The AI was right this time |
| What one failure means | Something is broken. Find the cause before you merge | It may be chance. Run the case again and count how often it fails |
| What to compare | Pass or fail | How many answers are right, over several runs |

## Tests

**Why they exist.** A code change can break a step of a run or remove a safety limit, and nobody may notice. The tests help you find the problem before the change reaches `main`.

**What they test.** They test our deterministic code, not the AI. Where the code would ask an AI model, the test gives it a fixed answer. The fixed answer keeps the test deterministic. The test then checks what our code does with that answer. For example, one test gives the answer "this is a setup problem" and checks that the app does not report a bug. The [prompt checks](#prompt-checks) test whether a real model gives the right answer.

This command runs all the tests in about one minute:

```bash
uv run pytest -q
```

There are four types. Some files mix types, so each file is listed under its main type.

| Type | What runs for real | What is fake |
|---|---|---|
| [Unit tests](#unit-tests) | One function or one small part | Everything around it |
| [Integration tests](#integration-tests) | Several parts of our code together | The AI model, the browser, Docker, and Google |
| [Project rule tests](#project-rule-tests) | The settings files, the `./bf` command, and the imports | Docker |
| [Browser and Docker tests](#browser-and-docker-tests) | A real browser, or real containers | The AI model is not used |

### Unit tests

Unit tests show exactly which part is broken, because each one checks a single part.

| File in `tests/` | What it checks |
|---|---|
| `test_page_steps.py` | A plan becomes a browser script with one line for each step. Text from a bug report cannot become code. |
| `test_failure_sorting.py` | A missing setting or a failed outside service is marked as a setup problem. A real bug on the same page is not hidden. |
| `test_feature_map.py` | The app finds the right feature map, and does not follow links out of the repository. |
| `test_investigate_boundaries.py` | The code search tells the model what failed, and shortens old results to fit the size limit. |
| `test_models.py` | Each AI task uses the model from its setting. |
| `test_prompts.py` | Every prompt version loads. A prompt with missing or wrong details is refused. |
| `test_redaction.py` | Keys are removed from every value before the event log saves it. |
| `test_docker_runner.py` | The Docker command has every safety limit. Each way a browser test can end gets the right result. |
| `test_sandbox_evidence.py` | A failed step saves the right script line, page details, and network errors. |
| `test_pr_human_review.py` | The pull request scan finds sensitive changes and never prints a secret. |

### Integration tests

Integration tests find mistakes between parts that each work alone.

| File in `tests/` | What it checks |
|---|---|
| `test_stage1.py` | Reading a report, from the text to the decision. A message that is not a bug report stops the run. |
| `test_stage2.py` | The rest of a run: plan the steps, try the page, judge a failure, and find the code. A page that works is never judged as a bug. Wrong steps are corrected only once. |
| `test_container_safety.py` | The app and the runner talk over a real socket. The runner refuses any request it does not expect, and ignores unsafe result files. |
| `test_keys.py` | The app loads its keys from a small local server that acts as Google. A missing, empty, or refused key stops the start. |
| `test_usage.py` | A run records how many tokens each model used, even when the run fails. |
| `test_prompt_checks.py` | The prompt check command loads its cases and marks right and wrong answers correctly. |

### Project rule tests

Project rule tests stop a change that would weaken the safety of the project.

| File in `tests/` | What it checks |
|---|---|
| `test_protections.py` | The containers in `compose.yaml` keep their limits. No container has both the keys and access to Docker. `./bf` refuses to run as root. |
| `test_package_boundaries.py` | The code in the sandbox never imports the code of the orchestrator. |

If one of these tests fails, a change may have weakened a limit. Do not edit the test only to make it pass.

### Browser and Docker tests

These tests find problems that a fake browser or a fake Docker cannot show. They do the same steps every time, but they depend on real programs. A slow computer can make one fail, so run it again before you look for a bug.

| File in `tests/` | What it checks |
|---|---|
| `test_repro_runner.py` | One test types `SAVE20` in the [demo shop](#demo-shop) in a real browser. It checks that the failure is found and saved. |
| `test_cleanup_docker.py` | Two copies of the bug finder run on one computer. Each copy deletes only its own containers. pytest skips this file on a computer without Docker. |

## Demo shop

**Why it exists.** To test a bug finder, you need a bug with a known cause. The demo shop has one, so a check can compare the app's answer with the right answer.

`demo_app/` is a small checkout page. It has a planted bug. The code `SAVE20` should lower the total from $100.00 to $80.00, but `server.py` divides by zero and the total does not change.

**Do not fix the planted bug.** These checks need it:

- The browser test in `test_repro_runner.py`
- The prompt checks for `plan_page_steps` and `investigate_codebase`
- Three cases in the stress test

## Prompt checks

**Why they exist.** The tests use fake AI answers, so they cannot show whether a prompt works. A small change to a prompt or a model can make the real answers worse. The prompt checks show which prompt got worse.

**What they test.** They are AI evaluations, often called evals. Each one tests one prompt with a real model, without a browser and without the rest of the app. A prompt check sends a saved case to the model. Code then compares the answer with the expected answer.

**What is deterministic.** The model's answer is non-deterministic. The marking is deterministic, because code does it and not another AI. A score can therefore change between two runs of the same prompt. Compare several runs before you say that a prompt got better or worse.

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

**What it tests.** It is an end-to-end evaluation. It sends bug reports through the whole app, with real models and a real browser, and compares each result with a known answer.

**What is deterministic.** The websites, the reports, and the marking stay the same. The AI answers are non-deterministic, so one run of a case proves little.

The code of the stress test is not in this repository yet. The wiki has the [cases, the score, and the commands of the stress test](https://github.com/wheresdiasd/bug-finder-orchestrator/wiki/Evaluation).

## Verification skills

**Why they exist.** Some problems are outside the tests, such as a broken link in the documentation or a retired model name. Each skill gives an AI coding agent the steps to check for one of these problems.

The commands in these skills are deterministic, except in `container-prompt-eval`, which calls a real model. In `pr-human-review`, the scan is deterministic, but the AI agent writes the explanation of each change.

| Skill | Why it exists | When to use it | Cost |
|---|---|---|---|
| [`verify-docs-sync`](../.agents/skills/verify-docs-sync/SKILL.md) | Links break and old names stay behind when files move | After you change the documentation | Free |
| [`verify-model-presets`](../.agents/skills/verify-model-presets/SKILL.md) | A run fails if its model name is wrong or retired | After you change a model name | Free |
| [`verify-mypy-ci`](../.agents/skills/verify-mypy-ci/SKILL.md) | A type check with wrong settings can pass and check nothing | After you change the type check | Free |
| [`verify-playwright-alignment`](../.agents/skills/verify-playwright-alignment/SKILL.md) | The browser may not start if the sandbox image and `uv.lock` have different Playwright versions | After you change the Playwright version or the sandbox image | Free |
| [`container-prompt-eval`](../.agents/skills/container-prompt-eval/SKILL.md) | AI answers are non-deterministic, so one run of the prompt checks proves little | When you want to run the prompt checks many times | **Paid** |
| [`pr-human-review`](../.claude/skills/pr-human-review/SKILL.md) | A person must see each sensitive change before the merge | Before you open a pull request | Free |

## What is not tested

- GitHub runs only deterministic checks. It does not check real AI answers, so a worse prompt can pass every check there.
- No automatic test runs the whole app.
- The checks cover two websites, the landing page and the demo shop.
