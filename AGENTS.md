# Working in this repo

Read the [product goals](docs/product.md) before you plan. They say what we build, for whom, and which principle wins.

**The codebase is the guide.** Developers and agents shape it together, so that the next agent finds the right way by reading the code.

| Principle | What you do |
|---|---|
| Product and code in sync | Tie each change to a product goal. Where they disagree, the goals win: fix the code, so it stops teaching the wrong thing. |
| Types carry the rules | Make a wrong state impossible to write, instead of warning about it. |
| Clear domain boundaries | Name things as the product does. Give each part one job, and check what enters it. |
| One pattern for each problem | Follow the pattern that is there. To improve it, change it everywhere. |
| Standards that check themselves | Turn a repeated correction into a type, a test or a lint rule. Write a page only for what code can't show. |
| Decide together | Agree with the developer before you change a boundary, a shared type or a pattern, spend money, or do what can't be undone. |
| Evidence before claims | Show what you checked, and say what you did not. |

## Corrections we don't want to repeat

| Rule | What enforces it |
|---|---|
| Pages use only names that are in the code, or say which ones are not ours | `tests/test_docs_check.py` |
| Run `./check` before you push. GitHub runs the same file | `tests/test_repo_checks.py` |
| A check runs in a test, not only when a skill is used | `tests/test_repo_checks.py` |
| No home folders or servers in this public repo | `tests/test_repo_checks.py` |
| A new step action, triage tag or stage gets a rule everywhere it matters | mypy |
| Errors are printed and logged only through `event_logger.py`, which hides keys | `tests/test_redaction.py` |
| Pages for people start with a picture or a short table, and use few words | Review |
| Raw pass and fail numbers come before what you think they mean | Review |

When the developer corrects you, fix the mistake and add its rule here. If the rule was already here with only a review behind it, make a type or a test hold it in the same change. Remove a rule once the mistake can't happen.

The rules on private details and on errors accept an exception on one line. Ask the developer first. Then write the reason, the end date and their name on that line, as [exceptions.py](tests/exceptions.py) shows.

The [technical notes](docs/README.md) lead to everything else.
