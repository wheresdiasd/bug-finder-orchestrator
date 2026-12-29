# Technical notes

This folder is for people who change the bug finder's code. To run the app, start with the [README](../README.md) and the [wiki](https://github.com/wheresdiasd/bug-finder-orchestrator/wiki).

## What is where

| To learn about | Read |
|---|---|
| Setup, keys and the first run | [README](../README.md) |
| The steps of a run, every command, common errors | [Wiki](https://github.com/wheresdiasd/bug-finder-orchestrator/wiki) |
| Libraries, model choices and settings | [tech-stack.md](tech-stack.md) |
| How a browser test is locked down, and its exit codes | [vps-sandbox-design.md](vps-sandbox-design.md) |
| Writing a feature map for a website | [feature_map.template.md](feature_map.template.md), with the [demo shop's map](../demo_app/feature_map.md) as an example |

## Find your way in the code

A run goes through these files in order:

| Step | File in `src/` | What it does |
|---|---|---|
| Start | `orchestrator/cli.py` | Reads the options, loads the keys, and prints the answer |
| 1. Read the report | `orchestrator/stage1_intent.py` | AI turns the report into a `BugIntent` |
| Steps 2 to 5 | `orchestrator/stage2_repro.py` | Runs the steps below in order |
| 2. Plan | `orchestrator/reproduce.py`, `page_steps.py` | AI plans the steps. Code checks them against the feature map and writes the browser test |
| 3. Try the page | `sandbox/docker_runner.py`, then `runner_service.py` | Sends the test to the runner, which starts a locked-down browser |
| Sort failures | `orchestrator/failure_sorting.py` | Code marks a missing setting or outside service as a setup problem |
| 4. Judge | `orchestrator/classify.py` | AI decides whether the failed step is the reported bug |
| 5. Find the code | `orchestrator/investigate.py`, `repo_agent.py` | AI searches the website's code. Code checks every quoted line |
| Decide | `orchestrator/gates.py` | The only place that decides whether a run continues |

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

## Old documents

These describe earlier designs or research. Do not use them to learn how the app works today.

| File | What it is |
|---|---|
| [try-the-page-first.md](try-the-page-first.md) | Why the app tries the page before it reads the code, with the measurements from December 2026 |
| [process-monitoring-benchmark.md](process-monitoring-benchmark.md) | A comparison of monitoring tools. No tool was chosen in it |
| [examples/oneup-landing-feature-map.md](examples/oneup-landing-feature-map.md) | An early feature map that breaks today's naming rules |
| `architecture.png`, `architecture_v2.png`, `deployment_topology.png` | An early plan with Modal, Redis and a live timeline. Those parts were never built. The `render_*.py` scripts draw these pictures |

## When you change the code

- Update the page that describes it in the same pull request. The wiki is a separate repository, so change it when the pull request is merged.
- Give each fact one home and link to it from other pages.
- Run the docs check. It finds broken links between files, and names of files that no longer exist:

  ```bash
  python3 .agents/skills/verify-docs-sync/scripts/check_docs.py
  ```
