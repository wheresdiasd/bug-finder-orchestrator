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

We don't say proven, root cause, fix or introduced by yet. The [product goals](product.md) promise them, but the bug finder can't do them today. The AI still reads a few older names, such as `FailureOpinion` and `problem_match`.

## One bug report, from start to result

Each arrow names the type that is handed over.

```mermaid
flowchart TD
    report(["Bug report"]) -->|BugReportInput| read["Understand the report"]
    read -->|ReportSummary| plan["Plan the page steps"]
    plan -->|CheckPlan| write["Write the check"]
    write -->|ValidatedScript| run["Run it in the sandbox"]
    run -->|"BrowserRecord, inside an Attempt"| judge["Give an opinion on the failed step"]
    judge -->|FailureOpinion| search["Search the code"]
    search -->|SuspectedCode| quotes["Look up every quote in its file"]
    quotes -->|QuoteCheckedCode| gate["Decide"]
    gate -->|RunResult| out(["Printed JSON"])

    classDef ai fill:#6d28d9,stroke:#4c1d95,color:#ffffff
    classDef code fill:#047857,stroke:#064e3b,color:#ffffff
    classDef box fill:#b45309,stroke:#78350f,color:#ffffff
    class read,plan,judge,search ai
    class write,quotes,gate code
    class run box
```

Purple is the AI model. Green is our code. Orange is the sandbox.

## Who checks what

mypy reads the code without running it and reports a value of the wrong kind. pydantic checks the values while the code runs.

| Type | Made by | Checked by | When it is wrong |
|---|---|---|---|
| `BugReportInput` | You, in [cli.py](../src/orchestrator/cli.py) | `validate_report_input` | The command stops |
| `ReportSummary` | AI | `ask` | The command stops |
| `CheckPlan` | AI | `ask`, then `plan_problem` | The AI gets one more try |
| `ValidatedScript` | [page_steps.py](../src/orchestrator/page_steps.py) | The safety rules in [script_validator.py](../src/sandbox/script_validator.py) | The check never runs |
| `BrowserRecord` | [docker_runner.py](../src/sandbox/docker_runner.py) | pydantic | A broken check gives `env_error`, never a bug |
| `FailureOpinion` | AI | `ask` | The stage fails |
| `SuspectedCode` | AI | `_quote_checked`, in [investigate.py](../src/orchestrator/investigate.py) | The AI gets one more try |
| `QuoteCheckedCode` | `_quote_checked` | mypy: no other type fits in the result | The run stops with `code_not_found` |
| `RunResult` | [gates.py](../src/orchestrator/gates.py) | It calculates every decision itself | A decision passed in is refused |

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
    A->>R: RunRequest (action, run_id, attempt, script)
    R->>R: parse_request checks all four
    alt a check fails
        R-->>A: refused, with the reason
    else all pass
        R->>B: repro.py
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
        failing_line: number or none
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

## If you change this, also change that

**Nothing** means that no check tells you. Those are the ones to remember.

| You change | Also change | What tells you |
|---|---|---|
| A field of `ReportSummary` | The saved prompt cases | A test |
| A field description that the AI reads | Run the paid prompt checks | **Nothing** |
| `StepAction` | `_code` in `page_steps.py` | mypy |
| `StepAction` | `CHECKS`, `_NO_VALUE` and `_NAME_OPTIONAL` | **Nothing** |
| `TriageTag` | `CODE_BUG_TAGS` or `SETUP_TAGS` | **Nothing** |
| `StageName` | `_stage_error_reason` | mypy |
| `StageName` | `STAGE_TIERS` | **Nothing** |
| `RunRequest` or `ContainerResult` | `parse_request` or `parse_reply` | A test |
| A key in `container_entry.py` | The reader in `docker_runner.py` | A test |
| Any sandbox file | Build both images: `./bf build` | **Nothing** |
| The form of a run ID | `state.py` and `RUN_ID_RE` | **Nothing** |
| A printed key | The answer types in [checks.py](../prompt_checks/checks.py) | A test |
| A printed key | The README example and the wiki | **Nothing** |
| `BF_RUNNER_SOCKET`, `BF_RUNS_DIR` or `BF_TARGET_URL` | The same value in both containers | **Nothing** |

## Around a run

| Contract | Type | Checked by |
|---|---|---|
| Prompt files | `PromptSpec` | `load_prompt`, each time a stage starts |
| Saved prompt cases | `CheckCase` | `load_dataset`, before the first paid call |
| Runner settings | `Settings` | The runner, when it starts |
| Keys | `GOOGLE_KEYS` | `load_keys`, before any stage |
| Event log | `EventType` | mypy, and keys are hidden before each write |
| LangSmith traces | `traced` | Keys are hidden before each upload, or nothing is sent |

## What the types do not promise

- **An intent is there.** mypy accepts a Stage 2 call without one. It raises `ValueError` when it runs.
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
