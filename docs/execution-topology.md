# How a browser test runs

A browser test goes from an AI's plan, to a structured JSON check specification (`CheckSpec`), to a locked-down browser, and back as a record. These are steps 2 and 3 of a run in [Find your way in the code](README.md#find-your-way-in-the-code). Both `runner` and `sandbox` validate the JSON specification before running it, so no generated Python code ever crosses a container boundary.

## Which container does what

A browser test passes through three containers, and it tests a fourth: one copy of the website.

[Trust Boundaries](vps-sandbox-design.md#1-trust-boundaries) lists what each one can reach.

`compose.yaml` starts `bug-finder`, `runner` and the website copies (5 by default, set by `BF_COPIES`). A website copy has no network of its own. The runner starts a new browser sandbox for every test and removes it when the test ends. Each test gets its own attempt folder, which holds `check.json` and the results. In `compose.yaml` the sandbox image is the `sandbox` service, built from `docker/playwright-sandbox/Dockerfile`. When the run finishes, `./bf run` starts a fifth container, `recorder`, to validate the single answer line and save `var/records/<run_id>.json` (see [Save the run record](#save-the-run-record)).

```mermaid
flowchart LR
  subgraph BF["bug-finder container: keys and internet, no Docker"]
    plan["Plan: the AI lists steps (CheckPlan)"]
    write["Build: page_steps.py builds CheckSpec"]
    record["Record: docker_runner.py reads the results"]
  end
  subgraph RUN["runner container: Docker, no keys, no network"]
    send["Send: runner_service.py validates CheckSpec and writes check.json"]
  end
  subgraph SB["browser sandbox container: no keys, no internet"]
    exec["Run: container_entry.py re-validates and interprets check.json"]
  end
  subgraph WEB["website container: one of the copies"]
    site["The website at 127.0.0.1:5173"]
  end
  plan --> write
  write -->|"CheckSpec as JSON over a Unix socket"| send
  send -->|"docker run, attempt folder at /work"| exec
  exec <-->|"shared network, 127.0.0.1"| site
  exec -->|"result.json, trace.zip, screenshot"| record
```

## Plan the steps

An AI reads the bug report and the website's [feature map](https://github.com/wheresdiasd/bug-finder-orchestrator/wiki/Feature-maps), a file that lists each feature, how to reach it and the names of its elements. It returns a `CheckPlan`, defined in [stage2_schemas.py](../src/orchestrator/stage2_schemas.py). The plan is data. The AI never writes code.

| Field | What it holds |
|---|---|
| `ways_in` | The ways to reach the feature, up to 5. Each has a `label`, a `route` (the address to open first, such as `/`) and `steps` that end with a check that the feature opened |
| `then` | The steps that every way in shares, ending with a check of the expected result |
| `phone_screen` | `true` when the feature or the report needs a narrow screen (390 by 844 instead of 1280 by 800) |
| `cannot_test` | Why the page cannot be tested, when the feature map has no matching feature. Otherwise empty |

If the report names one button or link, the plan has one way in. If it names none, the plan lists every way in that the feature map shows, up to 5.

Each step has an `action`, a `name` and a `value`. There are 9 actions, defined in `StepAction` in [check_spec.py](../src/sandbox/check_spec.py).

| Kind | Actions | What the value holds |
|---|---|---|
| Do what a user does | `click`, `type`, `choose`, `press` | The text to type, the option to choose, or the key to press (such as `Escape`). `click` has no value |
| Check the page | `see`, `not_see`, `text`, `address`, `attribute` | The words for `text`, part of the address for `address`, and a pair such as `aria-expanded=true` for `attribute` |

The `name` is copied from the feature map, where it appears in backticks. It is a `data-testid` (an attribute that the site's developers add to an element for tests) or an id such as `#total`. `address` has no name. `press` without a name presses the key on the whole page.

### What code checks before anything runs

`plan_problem()` in [page_steps.py](../src/orchestrator/page_steps.py) is plain code. It returns what is wrong with the plan, or `None` when the plan can run. It checks five things:

1. The plan has between 1 and 5 ways in (`MAX_WAYS_IN`), and each way has at most 50 steps (`MAX_STEPS`).
2. Every route starts with `/` but not `//`, so it stays on the same site.
3. Every way in, followed by `then`, ends with one of the five checks.
4. Every name is in the feature map. `names_in()` collects the allowed names matching `ELEMENT_NAME_RE` (`#?[A-Za-z0-9_-]+`): each ASCII word in backticks made of letters, digits, `-` and `_`, with an optional `#` in front.
5. Every step has what its action needs, such as a value for `type` or an `=` with a non-empty attribute name in an `attribute` value.

The demo shop's [feature map](../demo_app/feature_map.md) names `#subtotal`, `#total`, `#promo-code`, `#apply-promo` and `#promo-status`. A step that clicks `#apply-now` gets this answer: `'#apply-now' is not an element name in the feature map`.

`make_plan()` in [reproduce.py](../src/orchestrator/reproduce.py) asks the AI at most twice. If the first plan has a problem, the AI gets the problem with its second request. If the second plan fails too, the run gets a plan that holds only a `cannot_test` reason.

## Build the JSON check specification

`build_check_spec()` in `page_steps.py` turns each way in into one frozen `CheckSpec` validated by `parse_check_spec()` in [check_spec.py](../src/sandbox/check_spec.py). Its steps are the way's own `steps`, then the plan's `then`.

No Python code is generated. Every route, element name and value stays JSON data all the way into the sandbox container.

`parse_check_spec()` rejects any input that breaks one of these rules, raising `InvalidCheckSpecError`:

- Missing or extra keys on the check object (`route`, `phone_screen`, `steps`) or on any step (`action`, `name`, `value`).
- A route that does not start with `/`, starts with `//`, or exceeds `MAX_ROUTE_CHARS` (2048).
- A non-boolean `phone_screen`.
- Fewer than 1 or more than `MAX_STEPS` (50) steps, or a final step outside `CHECKS`.
- Any action outside the closed 9-value `StepAction` enum.
- Element names that do not match ASCII `ELEMENT_NAME_RE` (`#?[A-Za-z0-9_-]+`) or exceed `MAX_NAME_CHARS` (256), or missing/unexpected names or values for an action.
- Values over `MAX_VALUE_CHARS` (4096), invalid UTF-8 surrogates, or canonical JSON over `MAX_CHECK_BYTES` (64 KiB).

### Example: a promo code that does nothing

The bug report says: "I type SAVE20 at checkout, press Apply Promo, and the total stays at $100.00."

The demo shop's feature map says that `#promo-code` shows on the page at `/` without a click. It expects `#total` to show "$80.00" after SAVE20. The report names no way in, and the map lists one, so the AI returns one way in:

```json
{
  "ways_in": [
    {
      "label": "checkout page",
      "route": "/",
      "steps": [{ "action": "see", "name": "#promo-code", "value": "" }]
    }
  ],
  "then": [
    { "action": "type", "name": "#promo-code", "value": "SAVE20" },
    { "action": "click", "name": "#apply-promo", "value": "" },
    { "action": "text", "name": "#total", "value": "$80.00" }
  ],
  "phone_screen": false,
  "cannot_test": ""
}
```

The plan describes what a working page does. It never describes the bug. `plan_problem()` returns `None`, because the route is `/`, the last step is a `text` check, and all three names are in the feature map.

`build_check_spec()` turns the way in into this `check.json`:

```json
{
  "route": "/",
  "phone_screen": false,
  "steps": [
    {"action": "see", "name": "#promo-code", "value": ""},
    {"action": "type", "name": "#promo-code", "value": "SAVE20"},
    {"action": "click", "name": "#apply-promo", "value": ""},
    {"action": "text", "name": "#total", "value": "$80.00"}
  ]
}
```

Steps are numbered from `0` to `3`. If the total stays at "$100.00", step `3` (`text #total '$80.00'`) fails after 10 seconds. [Read the record](#read-the-record) shows how `failing_step` becomes the failed step.

## Send the test to the runner

`try_way()` in `reproduce.py` hands each `CheckSpec` to `run_in_docker()` in [docker_runner.py](../src/sandbox/docker_runner.py). `run_in_docker()` refuses anything that is not a `CheckSpec`. With the runner, all ways in run at the same time, one thread each. Each one gets its own attempt number.

The `bug-finder` container has no Docker access, so it asks the runner to start the browser. `request()` in [runner_client.py](../src/sandbox/runner_client.py) sends one line of JSON over a Unix socket. A Unix socket is a file that two programs use to talk to each other. The file is `runner.sock`, in the `runner-socket` volume, a Docker folder that both containers mount. `BF_RUNNER_SOCKET` holds its path.

The request has exactly four fields. This one is shortened:

```json
{"action": "run", "run_id": "6f90d8947e2d", "attempt": 2, "check": {"route": "/", "phone_screen": false, "steps": [...]}}
```

`request()` takes `run_id` and `attempt` from the name of the attempt folder, such as `6f90d8947e2d/attempt_2`. The caller never sends a folder, an image, a network or an address. The runner takes all of those from its own settings in `compose.yaml`. Before it sends anything, `run_in_docker()` also checks that the test is for `BF_TARGET_URL`, the one address the runner tests.

### What the runner checks

`parse_request()` in [runner_service.py](../src/sandbox/runner_service.py) refuses any request that breaks one of these rules:

| Rule | Limit | Constant |
|---|---|---|
| Time to read the request | 10 seconds | `REQUEST_DEADLINE_SECONDS` |
| Size of the request | 512 KiB | `MAX_REQUEST_BYTES` |
| Fields | Exactly `action`, `run_id`, `attempt` and `check`. `action` must be `run` | `FIELDS` |
| `run_id` | 12 lowercase hex characters | `RUN_ID_RE` |
| `attempt` | A whole number from 1 to 10 | `MAX_ATTEMPT` |
| `check` | Valid `CheckSpec` object, 1..50 steps, at most 64 KiB | `MAX_CHECK_BYTES`, `MAX_STEPS` |

Then the runner prepares the test:

1. It waits for a free website copy. No two tests share a copy, so the number of copies limits how many tests run at once.
2. It refuses the test when the disk has less than 10 GiB free (`disk_is_low()`).
3. `prepare_attempt()` creates `<run_id>/attempt_N/` with canonical `check.json` and an empty `artifacts/` folder. It refuses a folder that already exists, so it never overwrites a result.
4. `reset_website()` restarts the website copy and waits up to 60 seconds until Docker reports it healthy. Sign-ups and rate limits from one test never reach the next.
5. `build_docker_command()` in [launch.py](../src/sandbox/launch.py) builds the `docker run` command, and the runner starts the browser sandbox.

When a rule fails, the runner answers `{"refused": "<reason>"}`. `request()` turns that into a `RunnerError`, and the test ends as `env_error`.

```mermaid
sequenceDiagram
  participant BF as bug-finder
  participant RS as runner
  participant WS as website copy
  participant SB as browser sandbox
  BF->>RS: One JSON line on runner.sock (action, run_id, attempt, check)
  RS->>RS: parse_request validates fields and CheckSpec
  RS->>RS: prepare_attempt writes check.json and artifacts/
  RS->>WS: docker restart, then wait until healthy
  RS->>SB: docker run with the attempt folder at /work
  SB->>SB: _load_check_spec re-validates /work/check.json
  SB->>WS: Browser steps on the shared network
  SB->>SB: Write result.json and trace.zip in /work/artifacts/
  SB-->>RS: Exit code
  RS-->>BF: Exit code, stdout and stderr
  BF->>BF: Read the artifacts and match result.json to the exit code
```

### Without the runner

When you [run the bug finder without containers](https://github.com/wheresdiasd/bug-finder-orchestrator/wiki/Run-the-app#run-without-containers), `BF_RUNNER_SOCKET` is not set. Then `run_in_docker()` writes `check.json` itself and starts the browser sandbox with the same `build_docker_command()`, so that computer still needs Docker. The sandbox joins the network in `PLAYWRIGHT_DOCKER_NETWORK`, or no network at all. There is one website, so the ways in run one after another.

## Run the test in the sandbox

`build_docker_command()` locks the browser sandbox down. Its filesystem is read-only, it has no Linux capabilities, it cannot run as root, and it gets 2 GB of memory and one processor. The only folder it can write to is the attempt folder, mounted at `/work`. It joins the network of one website copy (`--network container:<copy>`). The browser reaches the site at `http://127.0.0.1:5173/`, and nothing else. [vps-sandbox-design.md](vps-sandbox-design.md) lists every flag and limit.

The image holds `src/sandbox/{__init__,check_spec,container_entry}.py` (read-only `0444`, `PYTHONDONTWRITEBYTECODE=1`) and runs `python3 -m src.sandbox.container_entry`. [container_entry.py](../src/sandbox/container_entry.py) works in this order:

1. `_load_check_spec()` reads `/work/check.json` (capped at `MAX_CHECK_BYTES`) and validates it with `parse_check_spec()`. If that fails, the test ends immediately with exit code `2` before starting Chromium.
2. It starts Chromium without a window. Each action waits up to 10 seconds, and each page load up to 15 seconds.
3. It records console errors, failed requests and a Playwright trace. Every browser event updates `/work/artifacts/.heartbeat`, which tells the runner that the browser is still working.
4. It turns off animations, sets the viewport (`390x844` for `phone_screen`, else `1280x800`), opens `urljoin(target_url, spec.route)` and waits up to 8 seconds for `networkidle`.
5. It loops through `spec.steps`, tracking `(current_step, current_statement)` and interpreting each step directly in `_run_step()` via an exhaustive `match step.action:` over the 9 `StepAction` values:

| Action | Playwright call in `_run_step()` |
|---|---|
| `click` | `locator.click()` |
| `type` | `locator.clear()`, `locator.press_sequentially(value)`, `expect(locator).not_to_have_value("")` |
| `choose` | `locator.select_option(value)` |
| `press` | `locator.press(value)`, or `page.keyboard.press(value)` without a name |
| `see` | `expect(locator).to_be_visible(timeout=10000)` |
| `not_see` | `expect(locator).to_be_hidden(timeout=10000)` |
| `text` | `expect(locator).to_contain_text(value, timeout=10000)` |
| `address` | `expect(page).to_have_url(re.compile(re.escape(value)), timeout=10000)` |
| `attribute` | `expect(locator).to_have_attribute(attr, expected, timeout=10000)` |

A name starting with `#` resolves via `page.locator(name)`. Any other name resolves via `page.get_by_test_id(name)`.

6. When a step fails, it saves a screenshot and what the page showed.
7. It always writes `result.json`, and exits with the code that the file names.

[The exit codes](vps-sandbox-design.md#4-exit-code-and-outcome-contract) say what happened, from `0` when every step passed to `3` when the page could not be reached.

A failed attempt leaves this folder:

```text
<run_id>/attempt_2/
  check.json
  artifacts/
    .heartbeat
    result.json
    console.json
    network_errors.json
    trace.zip
    error.txt
    failure.png
    page_evidence.json
```

For the promo code example, `result.json` names the 0-based step index that failed:

```json
{
  "exit_code": 1,
  "failing_step": 3,
  "failing_statement": "text #total '$80.00'"
}
```

A passing attempt has `"exit_code": 0`, `"failing_step": null`, and no `error.txt`, `failure.png` or `page_evidence.json`.

The runner stops a test that hangs or grows too big. `_run_with_heartbeat()` in `launch.py` removes the container when any of these happens:

- `.heartbeat` has not changed for 30 seconds.
- The test has run for 300 seconds.
- The attempt folder holds more than 500 MiB or 2000 files.
- The `bug-finder` process has gone away.

A stopped test ends as `env_error`. The container also kills itself after 330 seconds, in case the runner crashed.

## Read the record

The runner's answer holds the exit code and the last lines that the test printed. Everything else is in the attempt folder. `bug-finder` sees the run folders read-only, and `run_in_docker()` reads them into a `BrowserRecord`.

The sandbox wrote into that folder, so `bug-finder` does not trust the files and reads them carefully:

- [safe_results.py](../src/sandbox/safe_results.py) opens every file with `O_NOFOLLOW`. It refuses links and anything that is not a normal file. Otherwise a link could point at a key file.
- It reads at most 2 MiB of text from each file.
- `docker_runner.py` cuts long text and long lists, so a noisy page cannot flood the run.

`run_in_docker()` trusts the outcome only when the `exit_code` in `result.json` equals the container's real exit code. A missing or broken `result.json`, a mismatch, a refusal or a timeout all become `env_error`.

Then `_sort_result()` in `reproduce.py` reads `record.failing_step` directly. Steps count from 0, so `3` names the fourth step: the `text` check on `#total`. `_sort_result()` also corrects the outcome:

| Result from the sandbox | Final outcome | Why |
|---|---|---|
| A failure before step 0 (`failing_step` is `None`) | `env_error` | The page never opened. That is neither a bug nor a bad plan |
| `script_error` on a step | `assertion_failed` | A click that cannot happen is a failed step too |
| `script_error` with "strict mode violation" | `script_error` | Two elements share one name, so the plan is wrong |
| A failure that the page blames on a missing setting or an outside service | `setup_blocked` | `mark_setup_block()` in [failure_sorting.py](../src/orchestrator/failure_sorting.py) marks it as a setup problem |

Last, `RunResult` in [gates.py](../src/orchestrator/gates.py) picks the result that decides the run. It prefers `assertion_failed`, then `setup_blocked`, then any other failure.

If that is `assertion_failed`, an AI gives an opinion on whether the failed step is the reported bug. Every other outcome stops the run. [Why a run stops](contracts.md#why-a-run-stops) shows each reason.

## Save the run record

`bug-finder` never writes to disk. It emits one `FinishedRun` JSON line on an isolated stdout descriptor, and `./bf run` pipes it to `recorder` to write `var/records/<run_id>.json`.

```mermaid
flowchart LR
  subgraph BF["bug-finder container (--emit-finished-run)"]
    dup["stdout_for_one_answer() dup2(2, 1): stray stdout goes to stderr"]
    emit["finished_run_line(): redact secrets, storable(), write one line"]
  end
  subgraph HOST["./bf run on host"]
    cap["Cap stdout at 4 MiB + 1 byte in temp file"]
  end
  subgraph REC["recorder container: no network, no keys, no Docker"]
    parse["read_finished_run(): validate FinishedRun or make NoAnswer"]
    files["list_files(): hash plain artifacts (no symlinks or pipes)"]
    save["save_record(): .part, fsync, os.replace to var/records/&lt;run_id&gt;.json"]
  end
  dup --> emit --> cap -->|"stdin + --run-id, --customer, --application,<br>--app-commit, --report, --started-at,<br>--exit-code, --runs-dir, --records-dir"| parse
  parse --> files --> save
  save -->|"stdout: JSON answer"| OUT(["./bf run stdout"])
```

| Step | Where | Guarantees | On failure |
| --- | --- | --- | --- |
| `stdout_for_one_answer()` | `bug-finder` ([event_logger.py](../src/orchestrator/event_logger.py), [cli.py](../src/orchestrator/cli.py)) | Saves fd 1 and sends stray Python, C, and child stdout to stderr | Crashes emit a redacted `Crashed` `FinishedRun` line |
| Output cap and pipe | `./bf run` ([bf](../bf)) | Caps stdout at `4194305` bytes (`MAX_RECORD_BYTES` + 1); logs stderr to `var/logs/` | Oversized output becomes `NoAnswer` (`output_too_large`) |
| `read_finished_run()` | `recorder` ([save.py](../src/records/save.py)) | Requires one valid UTF-8 `FinishedRun` line matching `--run-id`, no duplicate keys or unstorable text | Saves `NoAnswer` and exits `3` (`EXIT_NO_ANSWER`) |
| `list_files()` | `recorder` ([save.py](../src/records/save.py)) | Opens folders (`O_DIRECTORY`, `O_NOFOLLOW`) and files (`O_NOFOLLOW`, `O_NONBLOCK`) to hash `ARTIFACT_NAMES` | Skips symlinks, pipes, and unreadable files |
| `save_record()` and `_answer_text()` | `recorder` ([save.py](../src/records/save.py)) | Writes `.part`, `fsync`s file and folder, renames atomically (sequential saves refuse overwrite), prints CLI JSON | Exits `0` (`EXIT_ANSWERED`), `3` (`EXIT_NO_ANSWER`), or `2` (`EXIT_NOT_SAVED`) |

See [customer-data.md](customer-data.md) and [What a run saves](contracts.md#what-a-run-saves) for the schema and database boundary.

## How check validation stays closed across containers

Earlier versions generated Python files and checked them with an AST denylist only inside `bug-finder`. That left a cross-container trust gap: neither `runner` nor `sandbox` re-checked the payload, and arbitrary Python constructs bypassed the denylist.

Now the check stays structured JSON from end to end, and the same stdlib-only `parse_check_spec()` validator runs at every seam:

```mermaid
flowchart LR
  subgraph BF["bug-finder"]
    b["build_check_spec(): parse_check_spec()"]
  end
  subgraph RUN["runner"]
    p["parse_request(): parse_check_spec() -> canonical check.json"]
  end
  subgraph SB["browser sandbox"]
    e["_load_check_spec(): parse_check_spec() -> _run_step()"]
  end
  b -->|"JSON CheckSpec over runner.sock"| p
  p -->|"canonical check.json in /work"| e
```

1. Both `docker/runner/Dockerfile` and `docker/playwright-sandbox/Dockerfile` copy `src/sandbox/check_spec.py`.
2. `container_entry.py` never imports or executes files from `/work`. It parses `/work/check.json` into a `CheckSpec` and dispatches only the closed 9-action `StepAction` enum inside `_run_step()`.
3. Dynamic Python execution (`getattr`, `__subclasses__`, `urllib.request`, `page.evaluate`, infinite loops) is unrepresentable in the wire format and rejected at both `runner_service.parse_request()` and `container_entry._load_check_spec()`.

For the separate host-level risks around `runner` holding `/var/run/docker.sock` and containers sharing host UID 1000, see [Known Boundary Gaps and Hardening Direction](vps-sandbox-design.md#5-known-boundary-gaps-and-hardening-direction).
