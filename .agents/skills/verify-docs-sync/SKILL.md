---
name: verify-docs-sync
description: Verify the bug finder's current documentation (relative links, anchors, stale terms, em dashes and code names) via the stdlib check_docs.py CLI. Use when checking or updating README.md, demo_app/feature_map.md or a page in docs/.
---

# Verify Docs Sync

Stdlib-only verification skill for the README, the demo shop's feature map and the current pages in `docs/`. Runs without network calls, containers, secrets, or live LLMs.

## Launch

No server or daemon is started. Verification runs against the target git worktree with Python 3 installed:

```bash
export REPO_ROOT="$(git rev-parse --show-toplevel)"
export EVIDENCE_DIR="$(mktemp -d /tmp/docs-check-XXXXXX)"
mkdir -p "$EVIDENCE_DIR"
```

Ready means `python3` and the helper script exist. Because checks are read-only, runs are safe to execute side by side when each uses its own temp files under `/tmp/`.

## Doctor

Single read-only readiness check before driving:

```bash
python3 --version \
  && test -x "$REPO_ROOT/.agents/skills/verify-docs-sync/scripts/check_docs.py" \
  && test -f "$REPO_ROOT/docs/vps-sandbox-design.md" \
  && test -f "$REPO_ROOT/docs/tech-stack.md" \
  && test -f "$REPO_ROOT/docs/try-the-page-first.md" \
  && test -f "$REPO_ROOT/README.md"
```

Exit `0` means the checkout is worth driving.

## Drive

Run the full integrity check:

```bash
python3 "$REPO_ROOT/.agents/skills/verify-docs-sync/scripts/check_docs.py" \
  --repo-root "$REPO_ROOT" \
  | tee "$EVIDENCE_DIR/check_output.txt"
```

Run a negative probe against a disposable temp copy in `/tmp/` to prove the checker fails non-zero on a broken link, a stale term, an em dash, or a type name that is not in the code:

```bash
TMP_BAD="$(mktemp /tmp/one14-bad-doc-XXXXXX.md)"
cat >"$TMP_BAD" <<'EOF'
# Probe

See [missing](./does-not-exist.md) and runner.py here. `NoSuchTypeName` is not in the code.
EOF
set +e
python3 "$REPO_ROOT/.agents/skills/verify-docs-sync/scripts/check_docs.py" \
  --repo-root "$REPO_ROOT" \
  --docs "$TMP_BAD" \
  >"$EVIDENCE_DIR/negative_probe.txt" 2>&1
PROBE_RC=$?
set -e
echo "negative_probe_exit_code=$PROBE_RC" | tee -a "$EVIDENCE_DIR/negative_probe.txt"
test "$PROBE_RC" -ne 0
```

See [features/README.md](features/README.md) and [features/docs-integrity.md](features/docs-integrity.md) for the mapped checks and gotchas.

## Evidence

Store proof artifacts in `$EVIDENCE_DIR`:

- `check_output.txt`: full stdout of `check_docs.py` on the real worktree docs (`[PASS]` for all four checks and exit `0`).
- `negative_probe.txt`: stdout/stderr plus `negative_probe_exit_code=1` from running the exact same checker on a seeded bad file in `/tmp/`.
- `summary.txt`: recorded commit SHA, branch, check counts, exit codes, and artifact paths.

Proof standards:

- Exercise the real `check_docs.py` CLI rather than ad-hoc greps.
- Capture both positive (`exit 0`) and negative (`exit 1`) outcomes.
- No mocks, no network access, no edits to repo docs during verification.

## Cleanup

Remove only the scratch temp file(s) created by this run. Never remove `$EVIDENCE_DIR` or its proof files:

```bash
rm -f "${TMP_BAD:-}"
ls -la "$EVIDENCE_DIR"
```

After cleanup, verify `check_output.txt`, `negative_probe.txt`, and `summary.txt` all remain present and non-empty.

## Helpers

- `scripts/check_docs.py` (executable, stdlib only):
  - Default run: `python3 .agents/skills/verify-docs-sync/scripts/check_docs.py --repo-root .`
  - JSON output: `python3 .agents/skills/verify-docs-sync/scripts/check_docs.py --repo-root . --json`
  - Targeted probe: `python3 .agents/skills/verify-docs-sync/scripts/check_docs.py --repo-root . --docs /tmp/probe.md`
  - Exit codes: `0` when all enabled checks pass, `1` when any check fails.
