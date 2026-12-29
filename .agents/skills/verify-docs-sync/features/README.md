# Docs sync verification map

This directory is the maintained source for verifying the ONE-14 documentation sync changes in this repository.

## Baseline preconditions

- Worktree is checked out on the target branch with `origin/main` resolvable.
- Python 3 and `git` are on `PATH`.
- `.agents/skills/verify-docs-sync/scripts/check_docs.py` is executable.
- `EVIDENCE_DIR` points to `/home/dev/.local/share/bug-finder-verification-evidence/ONE-14`.

## Driving conventions

- Run `check_docs.py` directly from the repo root or pass `--repo-root "$REPO_ROOT"`.
- Run negative probes only against disposable files created with `mktemp /tmp/...`.
- Delete scratch `/tmp/` files in cleanup, never proof artifacts in `EVIDENCE_DIR`.

## Feature entry contract

Each feature file starts with an H1 title and one summary paragraph, followed by exactly four H2 sections: `Sub-features`, `How to get to it (user POV)`, `Driving it with <harness>`, and `Gotchas`.

## Features

- [Docs integrity](./docs-integrity.md) verifies relative markdown links and anchors, stale terms, em dashes, and `README.md` parity with `origin/main`.
