# Agent guide

Start here, whichever AI agent you are. This page is a map. The pages it links to hold the detail.

## What we are building

A harness for engineering teams. It runs a faithful copy of a website in containers, can compare branches, and explains the root cause when something breaks. Read [the product definition](docs/product.md) before you plan or change anything. It is written by the product owner, so change it only when they ask.

## The rule that comes first

**The copy must behave exactly as the product does in production.** Do not switch off the internet, block an outside service or replace one with a stand-in because that is a common sandbox default. If isolation would change how the product behaves, keep controlled access, write down the boundary, and let the user decide.

The current code does not meet this rule yet. [Known gaps](docs/fidelity-check.md#known-gaps) lists where. Do not copy those gaps into new work.

## Before you plan or write code

1. Write the [Fidelity & Boundary Check](docs/fidelity-check.md) and show it to the user. This is required before any container design or code change. A change that cannot affect the copy still gets the check, in one line per part.
2. If the check finds something that makes the copy less faithful, stop and ask for approval of that trade-off.
3. Build Phase 1 only. For Phase 2, leave a clean place to plug it in and build nothing.

## Say what a test proved

- Name what was real and what was replaced, every time you report a result.
- Call a test "end-to-end" only if it used the real outside services, with test accounts.
- A test that used stand-ins shows whether our own code works. It does not show that the feature works in production.

## Limits you never loosen without approval

- No keys in the repository, in logs, or in a container that does not need them.
- No production keys, production database or real customer data in a copy. Use test accounts.
- Scripts made from an AI's answer run only in the disposable browser container, never on the host and never with `--network=host`.
- The container that holds the keys never controls Docker.
- This repository is public. Keep server addresses, customer details and business plans out of it.

If a safety test fails, fix your change. The one exception is a network limit that the user agreed to change. Then update the test in the same pull request and say so.

## Commands

| To do this | Run |
|---|---|
| Install | `uv sync` and `uv run playwright install chromium` |
| Test, free | `uv run pytest -q` |
| Check style and types | `uv run ruff check src tests prompt_checks` and `uv run mypy` |
| Check the docs | `python3 .agents/skills/verify-docs-sync/scripts/check_docs.py` |
| Run the app | `./bf build`, `./bf start <branch>`, `./bf run "<report>"`, `./bf stop` |

`./bf run` and the prompt checks cost money. Ask before you start them. Run the tests as a normal user, because the sandbox refuses to run as root.

## Where to look

| To learn about | Read |
|---|---|
| The product, its scope and its phases | [docs/product.md](docs/product.md) |
| The required check, and today's gaps | [docs/fidelity-check.md](docs/fidelity-check.md) |
| Which file does what | [docs/README.md](docs/README.md) |
| Tests and what they prove | [docs/testing.md](docs/testing.md) |
| How a browser test is isolated | [docs/vps-sandbox-design.md](docs/vps-sandbox-design.md) |
| Libraries, models and settings | [docs/tech-stack.md](docs/tech-stack.md) |

## Pull requests

- Work on a branch. A person merges.
- Fill in the pull request template, including the check above.
- Follow [the human review skill](.claude/skills/pr-human-review/SKILL.md) to list the sensitive changes.
- Update the page that describes what you changed in the same pull request.
