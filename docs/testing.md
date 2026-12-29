# Bug finder tests and checks

| Kind | What it tests | Result | When to run it | Cost |
|---|---|---|---|---|
| [Tests](#tests) | Our code and the safety limits, with fake AI answers | Deterministic | After every code change | Free |
| [Prompt checks](#prompt-checks) | One prompt at a time, with a real model | Non-deterministic | After you change a prompt or a model | **Paid** |
| [Stress test](#stress-test) | The whole app, with real models and a real browser | Non-deterministic | When you want a new score | **Paid** |

GitHub runs only the tests, together with the style check, the type check, and a dependency audit. The [verification skills](#verification-skills) check things that the tests do not cover, such as the links in the documentation.

## Deterministic and non-deterministic

Deterministic means that the same input gives the same result every time. Our code is deterministic. The answers of a real AI model are non-deterministic, so the same prompt can give a different answer on the next run.

In a run, a model reads the report, plans the steps, judges a failed step, and finds the code. Code checks the plan, does the steps in the browser, and decides whether the run continues.

Read the two kinds of result differently:

| | Tests | Prompt checks and stress test |
|---|---|---|
| One pass means | The code does what the test checks | The model was right this time |
| One failure means | Something is broken. Find the cause before you merge | It may be chance. Run the case again, and count the right answers over several runs |

In the prompt checks and the stress test, code marks each answer, so only the model's answer varies.

## Tests

A code change can break a step of a run or remove a safety limit, and nobody may notice. The tests help you find the problem before the change reaches `main`.

The tests check our code, not the AI. Where the code would ask a model, the test supplies a fixed answer and checks what the code does with it. For example, one test answers "this is a setup problem" and checks that the app does not report a bug. Only the [prompt checks](#prompt-checks) show whether a real model gives the right answer.

This command runs all the tests in about one minute:

```bash
uv run pytest -q
```

There are four types:

- **Unit tests** run one function or one small part. A failure shows exactly which part is broken.
- **Integration tests** run several parts of our code together, with a fake AI model, browser, Docker, and Google. They find mistakes between parts that each work alone.
- **Project rule tests** read the settings files, the `./bf` command, and the imports. One fails when a change weakens a safety limit, so do not edit the test only to make it pass.
- **Browser and Docker tests** use a real browser or real containers, and no AI model. They find problems that a fake browser or a fake Docker cannot show. A slow computer can make one fail, so run it again before you look for a bug.

Some files mix types. The table lists each file in `tests/` under its main type.

| File | Type | What it checks |
|---|---|---|
| `test_page_steps.py` | Unit | A plan becomes one script line for each step. Text from a bug report cannot become code. |
| `test_failure_sorting.py` | Unit | A missing setting or a failed outside service is a setup problem, and does not hide a real bug. |
| `test_feature_map.py` | Unit | The app finds the right feature map and stays inside the repository. |
| `test_investigate_boundaries.py` | Unit | The code search tells the model what failed, and fits the size limit. |
| `test_models.py` | Unit | Each AI task uses the model from its setting. |
| `test_prompts.py` | Unit | Every prompt version loads. A prompt with wrong details is refused. |
| `test_redaction.py` | Unit | Keys never reach the event log. |
| `test_docker_runner.py` | Unit | The Docker command has every safety limit. |
| `test_sandbox_evidence.py` | Unit | A failed step saves the right evidence. |
| `test_pr_human_review.py` | Unit | The pull request scan finds sensitive changes and never prints a secret. |
| `test_stage1.py` | Integration | A message that is not a bug report stops the run. |
| `test_stage2.py` | Integration | The rest of a run. A page that works is never judged as a bug. |
| `test_container_safety.py` | Integration | The runner refuses unexpected requests and ignores unsafe result files. |
| `test_keys.py` | Integration | A missing, empty, or refused key stops the start. |
| `test_usage.py` | Integration | A run records its token use, even when it fails. |
| `test_prompt_checks.py` | Integration | The prompt check command marks right and wrong answers correctly. |
| `test_protections.py` | Project rule | The containers keep their limits. No container has both the keys and access to Docker. |
| `test_package_boundaries.py` | Project rule | The sandbox code never imports the orchestrator code. |
| `test_repro_runner.py` | Browser | A real browser finds the planted bug in the [demo shop](#demo-shop). |
| `test_cleanup_docker.py` | Docker | Two copies of the bug finder each delete only their own containers. pytest skips this file on a computer without Docker. |

## Demo shop

To test a bug finder, you need a bug with a known cause. `demo_app/` is a small checkout page with one planted bug. The code `SAVE20` should lower the total from $100.00 to $80.00, but `server.py` divides by zero and the total does not change.

**Do not fix the planted bug.** These checks need it:

- The browser test in `test_repro_runner.py`
- The prompt checks for `investigate_codebase`
- Three cases in the stress test

## Prompt checks

A small change to a prompt or a model can make the real answers worse, and the tests cannot show it. The prompt checks show which prompt got worse.

They are AI evaluations, often called evals. Each one sends saved cases for one prompt to a real model, without a browser or the rest of the app. Code compares each answer with the expected answer.

| Prompt | Cases | A right answer | A wrong answer |
|---|---|---|---|
| `extract_bug_intent` | 13 | Tells a bug report from another kind of message | Sends the whole run after the wrong problem |
| `plan_page_steps` | 5 | Gives steps that can run, or says that the feature cannot be tested | Tests the wrong thing |
| `classify_bug_diagnosis` | 35 | Says whether the failed step is the reported bug | Reports a bug that is not there, or misses a real one |
| `investigate_codebase` | 3 | Names the file with the mistake first | Sends the developer to the wrong code |

To count the cases again, run `wc -l prompt_checks/datasets/*.jsonl`.

The wiki has the [commands and the costs of the prompt checks](https://github.com/wheresdiasd/bug-finder-orchestrator/wiki/Scripts#prompt-checks).

## Stress test

Each part can work alone while the whole app still gives a wrong answer. The stress test is an end-to-end evaluation. It sends bug reports through the whole app, with real models and a real browser, and compares each result with a known answer.

The score is how often the final answer is right. The stress test counts false bugs separately, because a false bug sends a developer after a problem that does not exist.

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

Only `container-prompt-eval` calls a real model, so only that skill costs money. The commands in the other skills are deterministic. In `pr-human-review`, a script finds the changes, and the AI agent writes the explanation of each change.

## What is not tested

- GitHub does not check real AI answers, so a worse prompt can pass every check there.
- No automatic test runs the whole app.
- The stress test covers two websites, a landing page and the demo shop.
