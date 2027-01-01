# Run Non-Bug Report (`./bf run` stopping at Stage 1)

## Sub-features

- Stage 1 (`extract_intent`) classifies greetings, questions, or non-bug text with `is_bug_report: false`.
- Gate 1 (`ReadingResult`) sets `proceed_to_stage2: false` and `status: "not_a_bug"`.
- The CLI prints the Stage 1 JSON directly without invoking Stage 2 or launching a Playwright sandbox container.
- Token usage for Stage 1 is still recorded to the JSONL event log.

## How to get to it (user POV)

```bash
./bf run "Hello, what is the weather today?"
```

Stdout is a Stage 1 JSON object containing `proceed_to_stage2: false`, `status: "not_a_bug"`, and no `stage2` key.

## Driving it with verify.py

- Free mode (`verify.py run`): runs `"Hello, what is the weather today?"` in every iteration right after the planted-bug case and saves `non-bug-answer.json`.
- Paid micro mode (`verify.py paid --mode micro`): sends `"Hello, what is the weather today?"` through real Stage 1 AI (~$0.001) to prove live Google key loading, model invocation, usage logging, and cost calculation without paying for a full Stage 2 run.

## Gotchas

- `./bf run` still checks `var/current-site.json`, `$BF_CUSTOMER_DIR/customer`, that `var/records` can be written, and `$BF_IDENTITY_DIR` before starting the `bug-finder` container, so `./bf start` must run first even for a non-bug report.
- The run saves `var/records/<run ID>.json` with ending `stopped_after_reading`, 1 step and no evidence files. `verify.py` checks it.
- Output shape differs from a Stage 2 run: the top-level JSON has `summary`, `proceed_to_stage2`, and `status`, with no `stage1` or `stage2` wrapper.
