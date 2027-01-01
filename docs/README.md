# Technical notes

This folder is for people who change the bug finder's code. To run the app, start with the [README](../README.md) and the [wiki](https://github.com/wheresdiasd/bug-finder-orchestrator/wiki).

## What is where

| To learn about | Read |
|---|---|
| What we are building, for whom, and the principles behind it | [product.md](product.md) |
| Setup, keys and the first run | [README](../README.md) |
| The steps of a run, every command, common errors | [Wiki](https://github.com/wheresdiasd/bug-finder-orchestrator/wiki) |
| Libraries, model choices and settings | [tech-stack.md](tech-stack.md) |
| The words we use, what each part of the code promises the next, and what holds each promise | [contracts.md](contracts.md) |
| Adding a field, a step action, a stop reason or a prompt | [change-a-contract.md](change-a-contract.md) |
| Tests, AI checks, verification skills and the demo shop | [testing.md](testing.md) |
| How a check is locked down, its exit codes, and the Docker socket and UID boundaries | [vps-sandbox-design.md](vps-sandbox-design.md) |
| How a browser test is planned, sent and run, and how its JSON check spec is validated across containers | [execution-topology.md](execution-topology.md) |
| Saved run records and database boundary | [customer-data.md](customer-data.md) |
| Why the app tries the page before it reads the code | [try-the-page-first.md](try-the-page-first.md) |
| Writing a feature map for a website | [feature_map.template.md](feature_map.template.md), with the [demo shop's map](../demo_app/feature_map.md) as an example |

## Find your way in the code

A run goes through these files in order. The last column shows which steps are [deterministic](testing.md).

| Step | File in `src/` | What it does | Deterministic |
|---|---|---|---|
| Start | `orchestrator/cli.py` | Reads the options, loads the keys, and prints the answer | Yes |
| 1. Read the report | `orchestrator/stage1_intent.py` | AI turns the report into a `ReportSummary` | No |
| Steps 2 to 5 | `orchestrator/stage2_repro.py` | Runs the steps below in order | The order is |
| 2. Plan | `orchestrator/reproduce.py`, `page_steps.py` | AI plans the steps. Code compares them with the feature map and writes the check | The plan is not. The comparison and the writing are |
| 3. Try the page | `sandbox/docker_runner.py`, then `runner_service.py` | Sends the check to the runner, which starts a locked-down browser | Yes, but a slow page can change the result |
| Sort failures | `orchestrator/failure_sorting.py` | Code marks a missing setting or outside service as a setup problem | Yes |
| 4. Opinion | `orchestrator/classify.py` | AI says whether the failed step is the reported bug | No |
| 5. Find the code | `orchestrator/investigate.py`, `repo_agent.py` | AI searches the website's code. Code looks up every quoted line | The search is not. The lookup is |
| Decide | `orchestrator/gates.py` | The only place that decides whether a run continues | Yes |
| 6. Save the record | `records/save.py`, `records/record.py` | Recorder checks the `FinishedRun` line and writes one `RunRecord` file in `var/records` | Yes |

[contracts.md](contracts.md) names the type that each step hands to the next.

The other folders:

| Folder | What it holds |
|---|---|
| `src/orchestrator/prompts/` | Every version of the four prompts. `manifest.json` names the active ones |
| `prompt_checks/` | Saved cases that test one prompt with a real model. **Running them costs money** |
| `tests/` | Free tests with fake models |
| `docker/` | One Dockerfile for each kind of container |
| `config/models.env` | The models that the containers use |
| `demo_app/` | A small shop with a planted bug, used by the tests |
| `.agents/skills/`, `.claude/skills/` | Checks and instructions for AI coding agents |

## When you change the code

- Update the page that describes it in the same pull request. The wiki is a separate repository, so change it when the pull request is merged.
- Give each fact one home and link to it from other pages.
- When you change a type that two parts of the code share, follow [change-a-contract.md](change-a-contract.md).
- Run the docs check. The tests run it too. In every page, it finds broken links and names that are not in the code:

  ```bash
  python3 .agents/skills/verify-docs-sync/scripts/check_docs.py
  ```
