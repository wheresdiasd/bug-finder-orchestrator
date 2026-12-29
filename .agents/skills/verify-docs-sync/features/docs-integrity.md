# Docs integrity

Docs integrity ensures the updated architecture, sandbox, and design-proposal documents link only to real files and headings, contain no retired names or em dashes, and leave `README.md` untouched relative to `origin/main`.

## Sub-features

- `relative-links-and-anchors` confirms every relative markdown link in `docs/vps-sandbox-design.md`, `docs/tech-stack.md`, and `docs/try-the-page-first.md` resolves to an existing file and matching GFM heading anchor.
- `stale-terms` rejects `\brunner\.py\b`, `repro_checkout\.py`, `srv2261724\.hstgr\.cloud`, `repro_exec\.py`, `STEP_HANDLERS`, and `v1\.58\.0` anywhere in those three docs.
- `em-dashes` rejects U+2014 em dash characters anywhere in those three docs.
- `readme-unchanged` confirms `README.md` has zero diff against `origin/main`.
- `negative-probe` proves the checker exits non-zero when given a broken link or stale term.

## How to get to it (user POV)

- Run `python3 .agents/skills/verify-docs-sync/scripts/check_docs.py --repo-root .` from the repository root.
- Pass `--json` when consuming results from another script or CI step.
- Pass `--docs <file> --skip-readme-check` to test a single file or negative probe copy.

## Driving it with check_docs.py

Preconditions:

- `Doctor` passed (`python3`, `git`, `origin/main`, executable script, and all target files present).
- `EVIDENCE_DIR` exists at `/home/dev/.local/share/bug-finder-verification-evidence/ONE-14`.

- **Run full check.** Execute `python3 "$REPO_ROOT/.agents/skills/verify-docs-sync/scripts/check_docs.py" --repo-root "$REPO_ROOT" --base-ref origin/main | tee "$EVIDENCE_DIR/check_output.txt"`. Exit code is `0`, all four checks print `[PASS]`, and the final line is `Summary: PASS (4/4 checks passed)`.
- **Confirm JSON output.** Execute `python3 "$REPO_ROOT/.agents/skills/verify-docs-sync/scripts/check_docs.py" --repo-root "$REPO_ROOT" --base-ref origin/main --json`. Output has `"ok": true` and `links_checked > 0`.
- **Run negative probe.** Create a temp file in `/tmp/` containing `[missing](./does-not-exist.md)` and `runner.py`, then execute `python3 "$REPO_ROOT/.agents/skills/verify-docs-sync/scripts/check_docs.py" --repo-root "$REPO_ROOT" --docs "$TMP_BAD" --skip-readme-check`. Exit code is `1`, `relative_links_and_anchors` and `stale_terms` both print `[FAIL]`, and the findings name the broken link and stale term.
- **Clean up probe.** Remove `$TMP_BAD` with `rm -f "$TMP_BAD"` and confirm `check_output.txt`, `negative_probe.txt`, and `summary.txt` still exist in `$EVIDENCE_DIR`.

## Gotchas

- `check_docs.py` strips fenced code blocks and inline code spans before parsing markdown links, so example syntax inside code fences is not checked as a link, while stale terms and em dashes are still checked across the full file.
- Heading anchor matching follows lowercase GFM slugging (punctuation removed, whitespace mapped to `-`, duplicate suffixes `-1`, `-2`). If a target markdown file uses HTML `<a id="...">` anchors, the checker will report a missing anchor.
- When passing `--docs` with a file under `/tmp/`, relative links resolve against `/tmp/`, and `--skip-readme-check` should be passed if you only want to probe the temp file.
- `README.md` is compared against `origin/main` by default; pass `--base-ref <ref>` if running in a repo whose default branch uses another ref name.
