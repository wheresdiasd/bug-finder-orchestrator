---
name: verify-docs-sync
description: Find broken links, em dashes and names that are not in the code in the repository's pages. Use when you change a page, or rename or remove something in the code.
---

# Verify Docs Sync

`tests/test_docs_check.py` runs these checks on every pull request. To run them alone:

```bash
python3 .agents/skills/verify-docs-sync/scripts/check_docs.py
```

| Check | Fails when |
|---|---|
| `relative_links_and_anchors` | A link points to a file or a heading that does not exist |
| `em_dashes` | A page has an em dash |
| `code_names` | A sentence or a Mermaid diagram uses a name that is not in the code. It skips other code blocks and the skill pages |

It reads every Markdown page that git tracks, except the prompts. A new page needs no setup, but run `git add` first.

If a name belongs to another tool or to a plan, say so once in the page: `<!-- Not in our code: HostConfig -->`. The check fails when such a name enters the code.

For one page, add `--docs <file>`. For machines, add `--json`. The exit code is `0` when every check passes and `1` when one fails.

It can't see a wrong sentence that uses only real names, an old name that is still a word somewhere in the code, or an old name that is one plain word, such as `escalated`, outside the two contract pages.
