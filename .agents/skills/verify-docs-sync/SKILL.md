---
name: verify-docs-sync
description: Verify that live docs (README.md, AGENTS.md, docs/vps-sandbox-design.md, docs/tech-stack.md) match code contracts, have valid relative links, contain no stale symbols, and that AGENTS.md only references existing repo paths.
---

# Verify Docs Sync

Run the stdlib-only verification script from the repo root (or pass `--repo-root`):

```bash
python3 .agents/skills/verify-docs-sync/scripts/verify_docs_sync.py --repo-root .
```

Pass `--json` for machine-readable output:

```bash
python3 .agents/skills/verify-docs-sync/scripts/verify_docs_sync.py --repo-root . --json
```

## Checks

1. `relative_markdown_links`: Verifies every relative Markdown link target in `README.md`, `AGENTS.md`, `docs/vps-sandbox-design.md`, and `docs/tech-stack.md` resolves to an existing path in the repository (skipping external URLs and in-page `#anchors`).
2. `forbidden_stale_strings`: Fails if any stale contract string (`STEP_HANDLERS`, `ReproPlan`, `MODAL_TOKEN_`, `langchain>=0.3.0`, `GEMINI.md`) appears in those four live docs.
3. `sandbox_contract_constants`: Parses `DEFAULT_IDLE_TIMEOUT_SECONDS` and `DEFAULT_MAX_TIMEOUT_SECONDS` from `src/sandbox/launch.py`, `EXIT_BOUNDARY_BLOCKED` from `src/sandbox/container_entry.py`, and `BOUNDARY_BLOCKED` from `src/sandbox/results.py`, then confirms `docs/vps-sandbox-design.md` and `docs/tech-stack.md` match those exact timeout numbers and exit code mapping (`4` / `boundary_blocked`).
4. `agents_md_paths`: Confirms `AGENTS.md` exists and every backticked repository path referenced in it resolves to an existing file or directory.

## Interpreting results

- Exit `0`: Every check passed (`[PASS]`, JSON `"ok": true`).
- Exit `1`: One or more checks failed (`[FAIL]`, JSON `"ok": false`). Fix every listed finding and rerun until exit `0`.
