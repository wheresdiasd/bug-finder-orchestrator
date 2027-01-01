# How a browser test runs

A browser test goes from an AI's plan, to a Python file, to a locked-down browser, and back as a record. These are steps 2 and 3 of a run in [Find your way in the code](README.md#find-your-way-in-the-code). The safety check on the Python file runs in a different container from the file itself, and the [last section](#why-the-script-check-has-a-gap) explains the gap that leaves.

## Which container does what

A browser test passes through three containers, and it tests a fourth: one copy of the website.

[Trust Boundaries](vps-sandbox-design.md#1-trust-boundaries) lists what each one can reach.

`compose.yaml` starts `bug-finder`, `runner` and the website copies (5 by default, set by `BF_COPIES`). A website copy has no network of its own. The runner starts a new browser sandbox for every test and removes it when the test ends. Each test gets its own attempt folder, which holds the Python file and the results. In `compose.yaml` the sandbox image is the `sandbox` service, built from `docker/playwright-sandbox/Dockerfile`. When the run finishes, `./bf run` starts a fifth container, `recorder`, to validate the single answer line and save `var/records/<run_id>.json` (see [Save the run record](#save-the-run-record)).

```mermaid
flowchart LR
  subgraph BF["bug-finder container: keys and internet, no Docker"]
    plan["Plan: the AI lists steps (CheckPlan)"]
    write["Write: page_steps.py writes repro.py"]
    record["Record: docker_runner.py reads the results"]
  end
  subgraph RUN["runner container: Docker, no keys, no network"]
    send["Send: runner_service.py checks the request and starts the test"]
  end
  subgraph SB["browser sandbox container: no keys, no internet"]
    exec["Run: container_entry.py runs repro.py in a browser"]
  end
  subgraph WEB["website container: one of the copies"]
    site["The website at 127.0.0.1:5173"]
  end
  plan --> write
  write -->|"repro.py as JSON over a Unix socket"| send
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

Each step has an `action`, a `name` and a `value`. There are 9 actions.

| Kind | Actions | What the value holds |
|---|---|---|
| Do what a user does | `click`, `type`, `choose`, `press` | The text to type, the option to choose, or the key to press (such as `Escape`). `click` has no value |
| Check the page | `see`, `not_see`, `text`, `address`, `attribute` | The words for `text`, part of the address for `address`, and a pair such as `aria-expanded=true` for `attribute` |

The `name` is copied from the feature map, where it appears in backticks. It is a `data-testid` (an attribute that the site's developers add to an element for tests) or an id such as `#total`. `address` needs no name. `press` without a name presses the key on the whole page.

### What code checks before anything runs

`plan_problem()` in [page_steps.py](../src/orchestrator/page_steps.py) is plain code. It returns what is wrong with the plan, or `None` when the plan can run. It checks five things:

1. The plan has between 1 and 5 ways in (`MAX_WAYS_IN`).
2. Every route starts with `/` but not `//`, so it stays on the same site.
3. Every way in, followed by `then`, ends with one of the five checks.
4. Every name is in the feature map. `names_in()` collects the allowed names: each word in backticks made of letters, digits, `-` and `_`, with an optional `#` in front.
5. Every step has what its action needs, such as a value for `type` or an `=` in an `attribute` value.

The demo shop's [feature map](../demo_app/feature_map.md) names `#subtotal`, `#total`, `#promo-code`, `#apply-promo` and `#promo-status`. A step that clicks `#apply-now` gets this answer: `'#apply-now' is not an element name in the feature map`.

`make_plan()` in [reproduce.py](../src/orchestrator/reproduce.py) asks the AI at most twice. If the first plan has a problem, the AI gets the problem with its second request. If the second plan fails too, the run gets a plan that holds only a `cannot_test` reason.

## Write the browser test

`write_script()` in `page_steps.py` turns each way in into one Python file, `repro.py`. The file holds one function, `repro(page, target_url)`. Its steps are the way's own `steps`, then the plan's `then`.

The file starts with a fixed header, `_HEADER`. The header turns off animations and sets the window size. Then it opens the route and waits up to 8 seconds until the page stops loading files. If the page keeps loading, the test goes on anyway.

After the header, `_code()` writes exactly one line per step. In this table, `element` stands for the element the name points to.

| Action | Line in `repro.py` |
|---|---|
| `click` | `element.click()` |
| `type` | `element.clear()`, then `element.press_sequentially(value)`, then a check that the box is not empty |
| `choose` | `element.select_option(value)` |
| `press` | `element.press(value)`, or `page.keyboard.press(value)` without a name |
| `see` | `expect(element).to_be_visible(timeout=10000)` |
| `not_see` | `expect(element).to_be_hidden(timeout=10000)` |
| `text` | `expect(element).to_contain_text(value, timeout=10000)` |
| `address` | `expect(page).to_have_url(re.compile(...), timeout=10000)` |
| `attribute` | `expect(element).to_have_attribute(name, value, timeout=10000)` |

A name that starts with `#` becomes `page.locator('#total')`. Any other name becomes `page.get_by_test_id('menu-open')`.

`_code()` puts every name and value through `repr()`, which writes it as a quoted Python string. Python reads it as text and never runs it. For example, the value `x'); import os; ('` becomes `"x'); import os; ('"` in the script. The header puts the route through `repr()` too.

Last, `write_script()` wraps the text in a `ValidatedScript` from [script_validator.py](../src/sandbox/script_validator.py). A `ValidatedScript` is a Python string that checks itself when it is created. It calls `validate_repro_script()`, which reads the code without running it. It raises `InvalidScriptError` when the code uses something that is not allowed. [Core Modules](vps-sandbox-design.md#2-core-modules) lists what that is.

`write_script()` also returns the line number of the first step. `_sort_result()` uses it later to name the step that failed.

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

`write_script()` turns the plan into this `repro.py`:

```python
import re
from urllib.parse import urljoin
from playwright.sync_api import TimeoutError, expect


def repro(page, target_url):
    page.emulate_media(reduced_motion="reduce")
    page.set_viewport_size({'width': 1280, 'height': 800})
    page.goto(urljoin(target_url, '/'))
    try:
        page.wait_for_load_state("networkidle", timeout=8000)
    except TimeoutError:
        pass
    expect(page.locator('#promo-code')).to_be_visible(timeout=10000)
    page.locator('#promo-code').clear(); page.locator('#promo-code').press_sequentially('SAVE20'); expect(page.locator('#promo-code')).not_to_have_value("")
    page.locator('#apply-promo').click()
    expect(page.locator('#total')).to_contain_text('$80.00', timeout=10000)
```

The header takes lines 1 to 13, so the steps are lines 14 to 17. If the total stays at "$100.00", the check on line 17 fails after 10 seconds. [Read the record](#read-the-record) shows how line 17 becomes the failed step.

## Send the test to the runner

`try_way()` in `reproduce.py` hands each `repro.py` to `run_in_docker()` in [docker_runner.py](../src/sandbox/docker_runner.py). `run_in_docker()` refuses anything that is not a `ValidatedScript`. With the runner, all ways in run at the same time, one thread each. Each one gets its own attempt number.

The `bug-finder` container has no Docker access, so it asks the runner to start the browser. `request()` in [runner_client.py](../src/sandbox/runner_client.py) sends one line of JSON over a Unix socket. A Unix socket is a file that two programs use to talk to each other. The file is `runner.sock`, in the `runner-socket` volume, a Docker folder that both containers mount. `BF_RUNNER_SOCKET` holds its path.

The request has exactly four fields. This one is shortened:

```json
{"action": "run", "run_id": "6f90d8947e2d", "attempt": 2, "script": "import re\nfrom urllib.parse import urljoin\n..."}
```

`request()` takes `run_id` and `attempt` from the name of the attempt folder, such as `6f90d8947e2d/attempt_2`. The caller never sends a folder, an image, a network or an address. The runner takes all of those from its own settings in `compose.yaml`. Before it sends anything, `run_in_docker()` also checks that the test is for `BF_TARGET_URL`, the one address the runner tests.

### What the runner checks

`parse_request()` in [runner_service.py](../src/sandbox/runner_service.py) refuses any request that breaks one of these rules:

| Rule | Limit | Constant |
|---|---|---|
| Time to read the request | 10 seconds | `REQUEST_DEADLINE_SECONDS` |
| Size of the request | 512 KiB | `MAX_REQUEST_BYTES` |
| Fields | Exactly `action`, `run_id`, `attempt` and `script`. `action` must be `run` | `FIELDS` |
| `run_id` | 12 lowercase hex characters | `RUN_ID_RE` |
| `attempt` | A whole number from 1 to 10 | `MAX_ATTEMPT` |
| `script` | Text of at most 64 KiB | `MAX_SCRIPT_BYTES` |

The runner does not read the Python inside `script`. [Why the script check has a gap](#why-the-script-check-has-a-gap) explains what that means.

Then the runner prepares the test:

1. It waits for a free website copy. No two tests share a copy, so the number of copies limits how many tests run at once.
2. It refuses the test when the disk has less than 10 GiB free (`disk_is_low()`).
3. `prepare_attempt()` creates `<run_id>/attempt_N/` with `repro.py` and an empty `artifacts/` folder. It refuses a folder that already exists, so it never overwrites a result.
4. `reset_website()` restarts the website copy and waits up to 60 seconds until Docker reports it healthy. Sign-ups and rate limits from one test never reach the next.
5. `build_docker_command()` in [launch.py](../src/sandbox/launch.py) builds the `docker run` command, and the runner starts the browser sandbox.

When a rule fails, the runner answers `{"refused": "<reason>"}`. `request()` turns that into a `RunnerError`, and the test ends as `env_error`.

```mermaid
sequenceDiagram
  participant BF as bug-finder
  participant RS as runner
  participant WS as website copy
  participant SB as browser sandbox
  BF->>RS: One JSON line on runner.sock (action, run_id, attempt, script)
  RS->>RS: parse_request checks the fields and the size
  RS->>RS: prepare_attempt writes repro.py and artifacts/
  RS->>WS: docker restart, then wait until healthy
  RS->>SB: docker run with the attempt folder at /work
  SB->>WS: Browser steps on the shared network
  SB->>SB: Write result.json and trace.zip in /work/artifacts/
  SB-->>RS: Exit code
  RS-->>BF: Exit code, stdout and stderr
  BF->>BF: Read the artifacts and match result.json to the exit code
```

### Without the runner

When you [run the bug finder without containers](https://github.com/wheresdiasd/bug-finder-orchestrator/wiki/Run-the-app#run-without-containers), `BF_RUNNER_SOCKET` is not set. Then `run_in_docker()` writes `repro.py` itself and starts the browser sandbox with the same `build_docker_command()`, so that computer still needs Docker. The sandbox joins the network in `PLAYWRIGHT_DOCKER_NETWORK`, or no network at all. There is one website, so the ways in run one after another.

## Run the test in the sandbox

`build_docker_command()` locks the browser sandbox down. Its filesystem is read-only, it has no Linux capabilities, it cannot run as root, and it gets 2 GB of memory and one processor. The only folder it can write to is the attempt folder, mounted at `/work`. It joins the network of one website copy (`--network container:<copy>`). The browser reaches the site at `http://127.0.0.1:5173/`, and nothing else. [vps-sandbox-design.md](vps-sandbox-design.md) lists every flag and limit.

The image holds one program, [container_entry.py](../src/sandbox/container_entry.py). It works in this order:

1. `_load_repro_fn()` loads `/work/repro.py` with `exec_module()`, which runs the file as Python, and finds the `repro` function. If that fails, the test ends with exit code `2`.
2. It starts Chromium without a window. Each action waits up to 10 seconds, and each page load up to 15 seconds.
3. It records console errors, failed requests and a Playwright trace. Every browser event updates `/work/artifacts/.heartbeat`, which tells the runner that the browser is still working.
4. It calls `repro(page, target_url)`.
5. When a step fails, it saves a screenshot and what the page showed.
6. It always writes `result.json`, and exits with the code that the file names.

[The exit codes](vps-sandbox-design.md#4-exit-code-and-outcome-contract) say what happened, from `0` when every step passed to `3` when the page could not be reached.

A failed attempt leaves this folder:

```text
<run_id>/attempt_2/
  repro.py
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

For the promo code example, `result.json` names the line that failed:

```json
{
  "exit_code": 1,
  "failing_line": 17,
  "failing_statement": "expect(page.locator('#total')).to_contain_text('$80.00', timeout=10000)"
}
```

A passing attempt has `"exit_code": 0`, `"failing_line": null`, and no `error.txt`, `failure.png` or `page_evidence.json`.

The runner stops a test that hangs or grows too big. `_run_with_heartbeat()` in `launch.py` removes the container when any of these happens:

- `.heartbeat` has not changed for 30 seconds.
- The test has run for 300 seconds.
- The attempt folder holds more than 500 MiB or 2000 files.
- The `bug-finder` process has gone away.

A stopped test ends as `env_error`. The container also kills itself after 330 seconds, in case the runner crashed.

## Read the record

The runner's answer holds the exit code and the last lines that the test printed. Everything else is in the attempt folder. `bug-finder` sees the run folders read-only, and `run_in_docker()` reads them into a `BrowserRecord`.

`repro.py` ran in the same folder, so it could have written anything there. `bug-finder` does not trust the files, so it reads them carefully:

- [safe_results.py](../src/sandbox/safe_results.py) opens every file with `O_NOFOLLOW`. It refuses links and anything that is not a normal file. Otherwise a link could point at a key file.
- It reads at most 2 MiB of text from each file.
- `docker_runner.py` cuts long text and long lists, so a noisy page cannot flood the run.

`run_in_docker()` trusts the outcome only when the `exit_code` in `result.json` equals the container's real exit code. A missing or broken `result.json`, a mismatch, a refusal or a timeout all become `env_error`.

Then `_sort_result()` in `reproduce.py` finds the failed step. It subtracts the first step line from `failing_line`. In the example, 17 - 14 = 3. Steps count from 0, so the fourth step failed: the `text` check on `#total`. `_sort_result()` also corrects the outcome:

| Result from the sandbox | Final outcome | Why |
|---|---|---|
| A failure before the first step | `env_error` | The page never opened. That is neither a bug nor a bad plan |
| `script_error` on a step | `assertion_failed` | A click that cannot happen is a failed step too |
| `script_error` with "strict mode violation" | `script_error` | Two elements share one name, so the plan is wrong |
| A failure that the page blames on a missing setting or an outside service | `setup_blocked` | `mark_setup_block()` in [failure_sorting.py](../src/orchestrator/failure_sorting.py) marks it as a setup problem |

Last, `RunResult` in [gates.py](../src/orchestrator/gates.py) picks the result that decides the run. It prefers `assertion_failed`, then `setup_blocked`, then any other failure.

If that is `assertion_failed`, an AI gives an opinion on whether the failed step is the reported bug. Every other outcome stops the run. [Why a run stops](contracts.md#why-a-run-stops) shows each reason.

## Save the run record

When `./bf run` finishes the pipeline, `bug-finder` does not write to disk itself. Instead, it emits one `FinishedRun` JSON line over an isolated stdout descriptor, and `./bf` pipes that line into the locked-down `recorder` container to write `var/records/<run_id>.json`.

```mermaid
flowchart LR
  subgraph BF["bug-finder container (--emit-finished-run)"]
    dup["stdout_for_one_answer() dup2(2, 1): stray stdout goes to stderr"]
    emit["finished_run_line(): redact secrets, storable(), write one line on saved fd"]
  end
  subgraph HOST["./bf run on host"]
    cap["Cap stdout at 4 MiB + 1 byte in temp file"]
  end
  subgraph REC["recorder container: no network, no keys, no Docker"]
    parse["read_finished_run(): validate FinishedRun or make NoAnswer"]
    files["list_files(): hash plain artifacts with O_NOFOLLOW and O_NONBLOCK"]
    save["save_record(): write .part, fsync, os.replace to var/records/<run_id>.json"]
  end
  dup --> emit --> cap -->|"stdin + --run-id, place, report, started-at"| parse
  parse --> files --> save
  save -->|"stdout: user-facing JSON answer"| OUT(["./bf run stdout"])
```

| Step | Where it runs | What it guarantees | On failure |
| --- | --- | --- | --- |
| `stdout_for_one_answer()` | `bug-finder` ([event_logger.py](../src/orchestrator/event_logger.py), [cli.py](../src/orchestrator/cli.py)) | `os.dup(1)` saves stdout and `os.dup2(2, 1)` sends Python `print`, C writes to fd 1, and child stdout to stderr | Uncaught pipeline errors become `Crashed` and still emit one redacted `FinishedRun` line |
| Output cap and pipe | `./bf run` ([bf](../bf)) | Caps `bug-finder` stdout at `4194305` bytes (`MAX_RECORD_BYTES` + 1) and logs stderr to `var/logs/` | Oversized output still reaches `recorder`, which records `NoAnswer` with `output_too_large` |
| `read_finished_run()` | `recorder` ([save.py](../src/records/save.py)) | Accepts only one UTF-8 JSON object line matching `FinishedRun` and `--run-id`, with no duplicate keys or unstorable text | Saves a `RunRecord` containing `NoAnswer` and exits `3` (`EXIT_NO_ANSWER`) |
| `list_files()` | `recorder` ([save.py](../src/records/save.py)) | Walks `BF_RUNS_DIR:ro` with `O_NOFOLLOW` and `O_NONBLOCK` to measure `trace.zip`, `failure.png`, and `page_evidence.json` | Symlinks, pipes, and unreadable files are skipped; the record is still saved |
| `save_record()` and `_answer_text()` | `recorder` ([save.py](../src/records/save.py)) | Writes `<run_id>.part`, `fsync`s file and folder, renames atomically to `var/records/<run_id>.json` without overwriting, then prints the CLI JSON answer | Exits `0` (`EXIT_ANSWERED`), `3` (`EXIT_NO_ANSWER` for `Crashed` or `NoAnswer`), or `2` (`EXIT_NOT_SAVED`) |

For the `RunRecord` fields, customer identity, and the separate `wheresdiasd/bug-finder-database` boundary, see [customer-data.md](customer-data.md) and [What a run saves](contracts.md#what-a-run-saves).

## Why the script check has a gap

The only check on the script runs in `bug-finder`. The script itself runs two containers later, in the browser sandbox.

```mermaid
flowchart LR
  subgraph BF["bug-finder"]
    v["validate_repro_script(): the only code check"]
  end
  subgraph RUN["runner"]
    p["parse_request(): fields and size only"]
  end
  subgraph SB["browser sandbox"]
    e["exec_module(): runs repro.py without a new check"]
  end
  v -->|"script passes"| p
  p -->|"script copied as it is"| e
```

`repro.py` comes from the old design. Before December 2026 an AI wrote the browser test as Python, so every script needed a check ([try-the-page-first.md](try-the-page-first.md)). Now the AI writes steps, and `page_steps.py` turns each step into one line. The sandbox still runs a Python file.

The gap has two causes.

1. The check runs in `bug-finder`, but the code runs in the sandbox. A `ValidatedScript` is a string, so the socket carries it as plain text. The runner checks only the fields and the size. The sandbox runs whatever file is in `/work`.
2. `script_validator.py` is a short list of banned code. Code it does not list passes. These five all pass today: `getattr(__builtins__, ...)`, tricks such as `().__class__.__bases__`, `urllib.request`, `page.evaluate()` (which runs any JavaScript in the page), and the endless loop `for _ in iter(int, 1)`.

Neither the runner nor the sandbox has the check's code, `script_validator.py`. `docker/runner/Dockerfile` copies only `__init__.py`, `launch.py` and `runner_service.py`. `docker/playwright-sandbox/Dockerfile` copies only `container_entry.py`.

The runner picks the image, the folder and the network itself, so `bug-finder` cannot change them. The script is the one thing it takes from `bug-finder` as it is. Yet `bug-finder` is where untrusted text arrives first, because it reads AI answers and has the internet.

A normal run is still safe. The AI never writes Python. `_code()` builds each line from a fixed pattern, `repr()` quotes every name, value and route, and every name must be in the feature map. So a bug report cannot add code to the script.

If other Python ever reached `repro.py`, the container limits would still hold. Inside them, the script could:

- Write a matching `result.json` and exit with the same code, so a failed test looks like a pass.
- Call any port on the website copy, because the sandbox shares its network.
- Lock its own result files, for example with `chmod 000`, so `bug-finder` reads nothing and the test ends as `env_error`.

It could not reach the internet, the keys or the computer it runs on. It runs as a normal user with no capabilities and a read-only filesystem, and its only network is one website copy's. For the separate host-level risks around `runner` holding `/var/run/docker.sock` and containers sharing host UID 1000, see [Known Boundary Gaps and Hardening Direction](vps-sandbox-design.md#5-known-boundary-gaps-and-hardening-direction).

There are two ways to close the gap:

1. Stop running Python. Send the step plan as JSON, and let a small fixed program in the sandbox do the steps. Then there is no script to check.
2. Keep `repro.py`, and run the check again in the runner and in `container_entry.py` before `exec_module()`. Replace the list of banned code with a list of the exact lines that `_code()` can write.
