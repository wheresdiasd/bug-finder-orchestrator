# Guide for coding agents

Read [what we are building](docs/product.md) before you plan or change anything. Most wrong plans in this repository came from good engineering applied to the wrong goal.

## What we are building, in short

A team reports a problem with its website. We run a loyal copy of that website, make the problem happen, and report the cause, the fix, and the change that introduced it. Today there is one website, a landing page, and one environment.

## The rule that decides most plans

**The copy must be the product as it is.** You may split it into containers for scale, reliability and security. You may not change what it does.

This mistake has already happened here. An agent planned the containers and gave them no internet, because that is normal for a sandbox. The landing page needs three outside services for signup, so they were all replaced with stand-ins. A signup test then passed without proving that signup works.

So before you plan a container, a network or a test:

1. List what the website needs in production, from its code. [Loyal copies](docs/loyal-copies.md) has the list for the landing page.
2. Keep each of those things working in your plan. Limit access to the addresses that the website needs. Do not remove access.
3. If you must replace something, say what the copy can no longer show, and ask the user first.

The code does not follow this rule everywhere yet. [Loyal copies](docs/loyal-copies.md#where-todays-copy-is-not-loyal) lists the gaps. A gap is work to do, not a pattern to follow.

## Build for today, leave room for later

Build for one website and one environment. More websites, more environments and a knowledge base for each customer come later. Keep facts about one website out of the shared code, and build nothing else for them now. [Now and later](docs/product.md#now-and-later) has the details.

## Say what a test proved

Name what was real, what ran in a test mode, and what was replaced. Call a test "end-to-end" only when every outside service was the real one. A test account counts as real. If one service was in a test mode that always passes, say so in the same sentence.

## Safety limits

- Never put a key in the repository, a log, or a container that does not need it.
- Never give a copy the production database or production keys. Use test accounts.
- Run a browser script made from an AI's answer only in the browser test container.
- Never give Docker control to the container that holds the keys.
- This repository is public. Keep server addresses, customer details and business plans out of it.

If a safety test fails, fix your change. If the test itself protects a gap in loyalty, ask the user before you change it.

## Commands

| Task | Command |
|---|---|
| Install | `uv sync`, then `uv run playwright install chromium` |
| Run the tests, as a normal user and not as root | `uv run pytest -q` |
| Check style and types | `uv run ruff check src tests prompt_checks`, then `uv run mypy` |
| Check the docs | `python3 .agents/skills/verify-docs-sync/scripts/check_docs.py` |
| Run the app | `./bf`, which prints its commands |

`./bf run` and the prompt checks cost money. Ask before you start them.

## Where to look next

| Question | Page |
|---|---|
| Who is it for, and what must it do? | [docs/product.md](docs/product.md) |
| What does the website need, and where does the copy differ? | [docs/loyal-copies.md](docs/loyal-copies.md) |
| Which file does what? | [docs/README.md](docs/README.md) |
| How do we test? | [docs/testing.md](docs/testing.md) |
| How is a browser test locked down? | [docs/vps-sandbox-design.md](docs/vps-sandbox-design.md) |
| Which libraries, models and settings do we use? | [docs/tech-stack.md](docs/tech-stack.md) |

For a pull request, follow [the human review skill](.claude/skills/pr-human-review/SKILL.md). A person merges.
