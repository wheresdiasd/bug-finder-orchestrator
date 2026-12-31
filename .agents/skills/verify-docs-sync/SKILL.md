---
name: verify-docs-sync
description: Find broken links, em dashes and names that left the code in the repository's pages. Use when you change a page, or rename or remove something in the code.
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

It reads every Markdown page that git tracks, except the prompts. A new page needs no setup, but run `git add` first. The names come from the code, so a rename needs no list of old names.

For one page, add `--docs <file>`. For machines, add `--json`. The exit code is `0` when every check passes and `1` when one fails.

It can't see a wrong sentence that uses only real names, or an old name that is also an ordinary word in the code.
