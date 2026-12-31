# Docs integrity

Docs integrity ensures the README and the current technical pages link only to real files and headings, and contain no retired names or em dashes. `DEFAULT_DOCS` in the script lists the pages. The contract pages must also name only types and tests that are in the code. `CODE_NAME_DOCS` lists those pages.

## Sub-features

- `relative-links-and-anchors` confirms every relative markdown link in those pages resolves to an existing file and matching GFM heading anchor.
- `stale-terms` rejects `\brunner\.py\b`, `repro_checkout\.py`, `srv2261724\.hstgr\.cloud`, `repro_exec\.py`, `STEP_HANDLERS`, `v1\.58\.0`, and, as whole words, the retired code names `bug_proven`, `not_reproduced`, `proof_does_not_match_report`, `guilty_files`, `ConfirmedCause`, `ReproProof`, `WayResult`, `ReproOutcome`, `boundary_blocked`, `BOUNDARY_BLOCKED`, `BoundaryType`, `blocking_boundary`, `Stage1Result`, `Stage2Result`, `exploratory_fallback`, `EXPLORATORY_FALLBACK`, `escalated`, `ESCALATED`, `diagnosis_round`, `with_cause`, `PLAN_FIX`, `plan_fix_failed`, `FIX_VERIFY`, `fix_verify_failed`, `UI_TO_CLIENT`, `ui_to_client`, `CLIENT_TO_BACKEND`, `client_to_backend`, `proceed_to_stage3`, `BugIntent`, `PagePlan`, `DiagnosticReport`, `ProofMatch`, `proof_match`, `same_failure`, `SAME_FAILURE`, `different_failure`, `DIFFERENT_FAILURE`, `CodeCause`, `IntentInputs`, `IntentExpected`, `IntentAnswer`, `DiagnosisInputs`, `DiagnosisExpected`, `DiagnosisAnswer`, `build_classify_diagnosis_messages` and `build_page_plan_messages` anywhere in those pages.
- `em-dashes` rejects U+2014 em dash characters anywhere in those pages.
- `code-names` rejects, in the pages of `CODE_NAME_DOCS`, a code span that is a capitalized name and is not a word in `src/` or `prompt_checks/`, and a code span that starts with `test_` and is not a word in `tests/`.
- `negative-probe` proves the checker exits non-zero when given a broken link, a stale term, or a type name that is not in the code.

## How to get to it (user POV)

- Run `python3 .agents/skills/verify-docs-sync/scripts/check_docs.py --repo-root .` from the repository root.
- Pass `--json` when consuming results from another script or CI step.
- Pass `--docs <file>` to test a single file or negative probe copy.

## Driving it with check_docs.py

Preconditions:

- `Doctor` passed (`python3`, executable script, and all target files present).
- `EVIDENCE_DIR` exists.

- **Run full check.** Execute `python3 "$REPO_ROOT/.agents/skills/verify-docs-sync/scripts/check_docs.py" --repo-root "$REPO_ROOT" | tee "$EVIDENCE_DIR/check_output.txt"`. Exit code is `0`, all four checks print `[PASS]`, and the final line is `Summary: PASS (4/4 checks passed)`.
- **Confirm JSON output.** Execute `python3 "$REPO_ROOT/.agents/skills/verify-docs-sync/scripts/check_docs.py" --repo-root "$REPO_ROOT" --json`. Output has `"ok": true` and `links_checked > 0`.
- **Run negative probe.** Create a temp file in `/tmp/` containing `[missing](./does-not-exist.md)`, `runner.py`, and the code span `NoSuchTypeName`, then execute `python3 "$REPO_ROOT/.agents/skills/verify-docs-sync/scripts/check_docs.py" --repo-root "$REPO_ROOT" --docs "$TMP_BAD"`. Exit code is `1`. `relative_links_and_anchors`, `stale_terms`, and `code_names` print `[FAIL]`, and the findings name the broken link, the stale term, and the type name.
- **Clean up probe.** Remove `$TMP_BAD` with `rm -f "$TMP_BAD"` and confirm `check_output.txt`, `negative_probe.txt`, and `summary.txt` still exist in `$EVIDENCE_DIR`.

## Gotchas

- `check_docs.py` strips fenced code blocks and inline code spans before parsing markdown links, so example syntax inside code fences is not checked as a link, while stale terms and em dashes are still checked across the full file.
- Heading anchor matching follows lowercase GFM slugging (punctuation removed, whitespace mapped to `-`, duplicate suffixes `-1`, `-2`). If a target markdown file uses HTML `<a id="...">` anchors, the checker will report a missing anchor.
- When passing `--docs` with a file under `/tmp/`, relative links resolve against `/tmp/`.
- `code-names` checks every page passed with `--docs`. Without `--docs` it checks only the pages of `CODE_NAME_DOCS`, because other pages also name the types of libraries.
- `code-names` compares only the first name of a dotted span, so `RunResult.no_such_field` passes. It skips fenced code blocks, and a span that holds a call or a space.
- `tests/test_docs_check.py` runs `code-names` on the contract pages in every pull request.
