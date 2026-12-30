# Docs integrity

Docs integrity ensures the README and the current technical pages link only to real files and headings, and contain no retired names or em dashes. `DEFAULT_DOCS` in the script lists the pages.

## Sub-features

- `relative-links-and-anchors` confirms every relative markdown link in those pages resolves to an existing file and matching GFM heading anchor.
- `stale-terms` rejects `\brunner\.py\b`, `repro_checkout\.py`, `srv2261724\.hstgr\.cloud`, `repro_exec\.py`, `STEP_HANDLERS`, and `v1\.58\.0` anywhere in those pages.
- `em-dashes` rejects U+2014 em dash characters anywhere in those pages.
- `negative-probe` proves the checker exits non-zero when given a broken link or stale term.

## How to get to it (user POV)

- Run `python3 .agents/skills/verify-docs-sync/scripts/check_docs.py --repo-root .` from the repository root.
- Pass `--json` when consuming results from another script or CI step.
- Pass `--docs <file>` to test a single file or negative probe copy.

## Driving it with check_docs.py

Preconditions:

- `Doctor` passed (`python3`, executable script, and all target files present).
- `EVIDENCE_DIR` exists.

- **Run full check.** Execute `python3 "$REPO_ROOT/.agents/skills/verify-docs-sync/scripts/check_docs.py" --repo-root "$REPO_ROOT" | tee "$EVIDENCE_DIR/check_output.txt"`. Exit code is `0`, all three checks print `[PASS]`, and the final line is `Summary: PASS (3/3 checks passed)`.
- **Confirm JSON output.** Execute `python3 "$REPO_ROOT/.agents/skills/verify-docs-sync/scripts/check_docs.py" --repo-root "$REPO_ROOT" --json`. Output has `"ok": true` and `links_checked > 0`.
- **Run negative probe.** Create a temp file in `/tmp/` containing `[missing](./does-not-exist.md)` and `runner.py`, then execute `python3 "$REPO_ROOT/.agents/skills/verify-docs-sync/scripts/check_docs.py" --repo-root "$REPO_ROOT" --docs "$TMP_BAD"`. Exit code is `1`, `relative_links_and_anchors` and `stale_terms` both print `[FAIL]`, and the findings name the broken link and stale term.
- **Clean up probe.** Remove `$TMP_BAD` with `rm -f "$TMP_BAD"` and confirm `check_output.txt`, `negative_probe.txt`, and `summary.txt` still exist in `$EVIDENCE_DIR`.

## Gotchas

- `check_docs.py` strips fenced code blocks and inline code spans before parsing markdown links, so example syntax inside code fences is not checked as a link, while stale terms and em dashes are still checked across the full file.
- Heading anchor matching follows lowercase GFM slugging (punctuation removed, whitespace mapped to `-`, duplicate suffixes `-1`, `-2`). If a target markdown file uses HTML `<a id="...">` anchors, the checker will report a missing anchor.
- When passing `--docs` with a file under `/tmp/`, relative links resolve against `/tmp/`.
