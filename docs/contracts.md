# Contracts and types

What each part of the bug finder hands to the next. To change something here, use [Change a contract](change-a-contract.md).

## Words we use

| Word | What it means |
|---|---|
| Bug report | What a person told us is wrong. We never call our own output a report |
| Run | Everything done for one bug report, from start to result |
| Test site | The website we start to try things on. Today it differs from the site visitors use |
| Check | Browser steps that end with what should happen |
| Attempt | One time we tried a check. It records what the browser did |
| Opinion | What the AI thinks about a step that failed |
| Suspected code | The lines the AI thinks are wrong. Code only checks that the quoted lines exist |
| Result | What a run tells the person at the end |
| Customer | Who a run is for. One lowercase name in `$BF_CUSTOMER_DIR/customer` |
| Application | The website's repository, named from its folder. Each record names it and its commit |
| Run ID | 12 lowercase hex characters that `./bf run` picks. Run folders and records are named by it |
| Record | What is saved about one run, in `var/records/<run_id>.json` (`record_version` 1). It is never changed after it is written, and is the public boundary handed off to the separate private repository `wheresdiasd/bug-finder-database` |

We don't say proven, root cause, fix or introduced by yet. The [product goals](product.md) promise them, but the bug finder can't do them today.

## One bug report, from start to result

Each arrow names the type that is handed over.

```mermaid
flowchart TD
    report(["Bug report"]) -->|BugReportInput| read["Understand the report"]
    read -->|ReportSummary| plan["Plan the page steps"]
    plan -->|CheckPlan| write["Build the check spec"]
    write -->|CheckSpec| run["Run it in the sandbox"]
    run -->|"BrowserRecord, inside an Attempt"| judge["Give an opinion on the failed step"]
    judge -->|FailureOpinion| search["Search the code"]
    search -->|SuspectedCode| quotes["Look up every quote in its file"]
    quotes -->|QuoteCheckedCode| gate["Decide"]
    gate -->|"RunResult, inside a FinishedRun"| save["Save in the recorder"]
    save -->|RunRecord| out(["Record file and printed JSON"])

    classDef ai fill:#2b6cb0,stroke:#1e4e8c,color:#ffffff
    classDef code fill:#475569,stroke:#334155,color:#ffffff
    classDef box fill:#0f766e,stroke:#115e59,color:#ffffff
    class read,plan,judge,search ai
    class write,quotes,gate,save code
    class run box
```

Blue is the AI model. Grey is our code. Teal is the sandbox.

## Who checks what

mypy reads the code without running it and reports a value of the wrong kind. pydantic checks the values while the code runs.

| Type | Made by | Checked by | When it is wrong |
|---|---|---|---|
| `BugReportInput` | You, in [cli.py](../src/orchestrator/cli.py) | `validate_report_input` | The command stops |
| `ReportSummary` | AI | `ask` | The command stops |
| `CheckPlan` | AI | `ask`, then `plan_problem` | The AI gets one more try |
| `CheckSpec` | [page_steps.py](../src/orchestrator/page_steps.py) | `parse_check_spec` in [check_spec.py](../src/sandbox/check_spec.py), checked again at both `runner` and `sandbox` | The check never runs |
| `BrowserRecord` | [docker_runner.py](../src/sandbox/docker_runner.py) | pydantic | A broken check gives `env_error`, never a bug |
| `FailureOpinion` | AI | `ask` | The stage fails |
| `SuspectedCode` | AI | `_quote_checked`, in [investigate.py](../src/orchestrator/investigate.py) | The AI gets one more try |
| `QuoteCheckedCode` | `_quote_checked` | mypy: no other type fits in the result | The run stops with `code_not_found` |
| `RunResult` | [gates.py](../src/orchestrator/gates.py) | It calculates every decision itself | A decision passed in is refused |
| `FinishedRun` | [cli.py](../src/orchestrator/cli.py), with `--emit-finished-run` | `read_finished_run`, in [save.py](../src/records/save.py) | The record says `NoAnswer` |
| `RunRecord` | [save.py](../src/records/save.py), in the recorder container | pydantic | Nothing is saved, and `./bf run` prints what the bug finder printed |

`ask`, in [models.py](../src/orchestrator/models.py), is the only way in for an AI answer.

## What the AI answers

```mermaid
classDiagram
    direction LR
    class ReportSummary {
        is_bug_report: bool
        page: text
        expected_behavior: text
        actual_behavior: text
        possible_failure: text
        missing_info: list of text
    }
    class FailureOpinion {
        problem_match: ProblemMatch
        triage_tag: TriageTag
        confidence: 0 to 1
        evidence_summary: text
    }
    class SuspectedCode {
        causes: list of CodeQuote
        reason: text
    }
    class CodeQuote {
        file: path
        quote: one line of code
        why: text
    }
    SuspectedCode --> CodeQuote
```

```mermaid
classDiagram
    direction LR
    class CheckPlan {
        ways_in: 1 to 5 ways
        then: list of Step
        phone_screen: bool
        cannot_test: text
    }
    class WayIn {
        label: text
        route: path on the site
        steps: list of Step
    }
    class Step {
        action: StepAction
        name: element
        value: text
    }
    CheckPlan --> WayIn
    WayIn --> Step
    CheckPlan --> Step
```

The AI also reads the `description` of each field. **A changed description is a changed prompt.**

## The trip to the sandbox

```mermaid
sequenceDiagram
    participant A as Bug finder
    participant R as Runner
    participant B as Browser container
    A->>R: RunRequest (action, run_id, attempt, check)
    R->>R: parse_request checks all four
    alt a check fails
        R-->>A: refused, with the reason
    else all pass
        R->>B: check.json
        B-->>A: result files, in the shared run folder
        B-->>R: exit code and output
        R-->>A: ContainerResult (exit_code, stdout, stderr, timeout_error)
    end
    A->>A: builds the BrowserRecord
```

- The browser container is not trusted. A missing or odd evidence file counts as empty.
- The exit code counts only when `result.json` has the same one. Otherwise the outcome is `env_error`.

```mermaid
classDiagram
    direction LR
    class Attempt {
        label: text
        steps: list of text
        failed_step: position or none
        script: text
        record: BrowserRecord
    }
    class BrowserRecord {
        outcome: AttemptOutcome
        exit_code: number
        error: text or none
        attempt: number
        repro_script_path: path
        artifacts_dir: path
        failure_screenshot_path: path or none
        trace_path: path or none
        console_errors: list
        network_errors: list
        page_evidence: PageEvidence or none
        failing_step: number or none
        failing_statement: text or none
        setup_problem: SetupProblem or none
    }
    class PageEvidence {
        page_url: text or none
        page_title: text or none
        aria_snapshot: text or none
        interactive_controls: list
        status_and_alerts: list
        failed_requests: list
        network_responses: list
    }
    Attempt --> BrowserRecord
    BrowserRecord --> PageEvidence
```

## Why a run stops

`RunResult` asks these questions in order. The first "no" is the `stop_reason`.

```mermaid
flowchart TD
    a["Did every stage finish?"] -->|no| a1["reproduce_failed<br>classify_failed<br>code_search_failed"]
    a -->|yes| b["Did a check run?"]
    b -->|no| b1["nothing_was_run"]
    b -->|yes| c["Did a step fail?"]
    c -->|"no, all worked"| c1["problem_not_seen"]
    c -->|"no, setup is broken"| c2["setup_problem"]
    c -->|"no, the check broke"| c3["could_not_test"]
    c -->|yes| d["Is there an opinion?"]
    d -->|no| d1["not_judged"]
    d -->|yes| e["Is the setup fine?"]
    e -->|no| c2
    e -->|yes| f["Is it the reported bug?"]
    f -->|no| f1["different_problem"]
    f -->|yes| g["Is it a bug in the code?"]
    g -->|no| g1["not_a_code_bug"]
    g -->|yes| h["Problem seen. Is the quoted line in its file?"]
    h -->|no| h1["code_not_found"]
    h -->|yes| ok(["no stop reason"])

    classDef stop fill:#b91c1c,stroke:#7f1d1d,color:#ffffff
    classDef good fill:#047857,stroke:#064e3b,color:#ffffff
    class a1,b1,c1,c2,c3,d1,f1,g1,h1 stop
    class ok good
```

## What a run saves

`./bf run` gives the bug finder a run ID. The bug finder prints one `FinishedRun` line, and everything
else it prints goes to stderr. The recorder, a container with no keys, no network and no Docker, checks
that line and writes one `RunRecord` to `var/records/<run_id>.json`. It prints the same answer that the
bug finder printed before records.

```mermaid
classDiagram
    direction LR
    class RunRecord {
        record_version: 1
        run_id: run ID
        place: Place
        report: text
        started_at: UTC time
        finished: FinishedRun or NoAnswer
        files: list of FileRef
    }
    class Place {
        customer: name
        application: name
        app_commit: commit
    }
    class FileRef {
        attempt: number
        name: ArtifactName
        path: path in the runs folder
        size: bytes
        sha256: hash
    }
    class NoAnswer {
        kind: no_answer
        reason: NoAnswerReason
        exit_code: number or none
    }
    RunRecord --> Place
    RunRecord --> FileRef
    RunRecord --> NoAnswer
    RunRecord --> FinishedRun
```

```mermaid
classDiagram
    direction LR
    class FinishedRun {
        run_id: run ID
        ended_at: UTC time
        ending: Ending
        attempts: list of Attempt
        steps: list of StepUse
        tokens: ModelTokens for each model
        feature_map: text or none
        bug_finder_commit: commit
    }
    class StepUse {
        sequence: number
        step: StageName
        model: provider and model
        prompt_version: text
        prompt_hash: text
    }
    class ModelTokens {
        input_not_cached: number
        input_cached: number
        cache_write: number
        output: number
    }
    class StoppedAfterReading {
        kind: stopped_after_reading
        reading: ReadingResult
    }
    class Tested {
        kind: tested
        reading: ReadingResult
        result: RunResult
    }
    class Crashed {
        kind: crashed
        stage: StageName or none
        error_type: text
        error: text
        reading: ReadingResult or none
    }
    FinishedRun --> StepUse
    FinishedRun --> ModelTokens
    FinishedRun --> StoppedAfterReading
    FinishedRun --> Tested
    FinishedRun --> Crashed
```

- `var/records/<run_id>.json` (`record_version = 1`) is the public boundary for downstream persistence in the separate private repository `wheresdiasd/bug-finder-database` (whose `main` branch holds the schema, append-only migrations, `setup-database`, and one-shot `./bf-db send` sender). This repository writes and validates `RunRecord` files; database code, migrations and database credentials stay outside this repository.
- Changing `RunRecord` (or any model inside it) requires keeping compatibility with downstream v1 consumers such as `wheresdiasd/bug-finder-database`, and bumping `record_version` for breaking changes.
- `save_record` writes to `<run_id>.part` and renames it atomically to `<run_id>.json`, leaving any existing record untouched.
- A `NoAnswer` is made only by the recorder, so a bug finder line can't say that it gave none.
- `outcome_for_db` turns any record into a status and a reason to stop. mypy reports a new ending that it misses.
- Text is saved without NUL or lone surrogates, and keys are hidden, before the line is written and again in the recorder.
- An evidence file that is a link, a pipe or anything but a plain file is left out of `files`. Only the names in `ARTIFACT_NAMES` (`trace.zip`, `failure.png`, `page_evidence.json`) are listed.

## Around a run

| Contract | Type | Checked by |
|---|---|---|
| Prompt files | `PromptSpec` | `load_prompt`, each time a stage starts |
| Saved prompt cases | `CheckCase` | `load_dataset`, before the first paid call |
| Runner settings | `Settings` | The runner, when it starts |
| Keys | `GOOGLE_KEYS` | `load_keys`, before any stage |
| Event log | `EventType` | mypy, and keys are hidden before each write |
| Errors on the terminal | `write_stderr` | Keys are hidden in it, and `load_keys` sends crashes through it |
| LangSmith traces | `traced` | Keys are hidden before each upload, or nothing is sent |

## What the types do not promise

- **A summary is there.** mypy accepts a Stage 2 call without one. It raises `ValueError` when it runs.
- **An evidence key is spelled right.** `entry.get("visble")` passes mypy and finds nothing.
- **A checked quote is the cause.** The quote check proves only that the line is in the file.
- **A `RunId` or `QuoteCheckedCode` was checked.** Code can still build one by hand. A test refuses that for `QuoteCheckedCode`.
- **The tests are typed.** mypy does not read `tests/`.

## Where mypy takes a value on trust

| Where | Error code | Why |
|---|---|---|
| `tracing.traced` | `return-value` | LangSmith hides the function's arguments |
| `tracing._replace_request_with_retries` | `explicit-any` | It passes on arguments that it never reads |
| `tracing._replace_request_with_retries` | `method-assign` | It replaces a method on purpose |
| `repo_agent.create_repo_agent` | `explicit-any` | LangChain has no common type for middleware |
| `keys._sign_in` | `no-untyped-call` | The google-auth function has no types |
| `launch._keep_tail` | `attr-defined` | Python's own types leave out `read1` |
| `pyproject.toml`, the gates | `prop-decorator` | mypy refuses pydantic's `@computed_field` |
| `pyproject.toml`, LangSmith | `implicit_reexport` | LangSmith does not mark what it exports |
