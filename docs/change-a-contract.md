# Change a contract

Pick your change, then follow its table. **Nothing** in the last column means that no check reminds you.

| I want to | Go to |
|---|---|
| Add a field to an AI answer | [AI answer](#add-a-field-to-an-ai-answer) |
| Add a field to a browser record | [Browser record](#add-a-field-to-a-browser-record) |
| Add a field to the runner's request or reply | [Runner](#add-a-field-to-the-runners-request-or-reply) |
| Add a field to the result | [Result](#add-a-field-to-the-result) |
| Add a step action | [Step action](#add-a-step-action) |
| Add a stop reason | [Stop reason](#add-a-stop-reason) |
| Change `RunRecord`, `FinishedRun`, a printed key, a triage tag, a stage or a run ID | [Smaller changes](#smaller-changes) |
| Add or edit a prompt | [Prompt](#add-or-edit-a-prompt) |
| Prove that mypy catches a mistake | [Type case](#add-a-type-case) |
| Silence mypy | [Exemption](#when-mypy-complains) |

## The loop

```mermaid
flowchart LR
    edit["Edit"] --> mypy["uv run mypy"]
    mypy -->|error| edit
    mypy -->|clean| check["./check"]
    check -->|failure| edit
    check -->|"changed the sandbox"| build["./bf build"]
    check -->|"changed what the AI reads"| paid["Paid prompt checks"]
```

The [wiki](https://github.com/wheresdiasd/bug-finder-orchestrator/wiki/Scripts#prompt-checks) gives the command for the paid prompt checks.

## Add a field to an AI answer

| # | Do | Where | If you forget |
|---|---|---|---|
| 1 | Add the field with a `description` | `schemas.py` or `stage2_schemas.py` | |
| 2 | Pass it wherever code builds the type | The places that mypy names | mypy: `call-arg` |
| 3 | Pass it in the tests | The tests that fail | Tests: `Field required` |
| 4 | For `ReportSummary`, add it to every saved case | `prompt_checks/datasets/` | A test names the file and the case |
| 5 | Add it to the diagram | [contracts.md](contracts.md#what-the-ai-answers) | A test |
| 6 | Run the paid prompt checks | | **Nothing** |

Steps 2 to 4 are only for a field without a default.

## Add a field to a browser record

| # | Do | Where | If you forget |
|---|---|---|---|
| 1 | Write the key | `container_entry.py` | |
| 2 | Add the field, with a default | `PageEvidence` or `BrowserRecord` | A test names the key |
| 3 | For `result.json`, read the key | `_read_result_metadata` | **Nothing** |
| 4 | Add the key to the comparison | `test_the_reader_takes_everything_the_browser_container_writes` | That test |
| 5 | Show it to the AI | `stage2_prompts.py` | **Nothing** |
| 6 | Add it to the diagram | [contracts.md](contracts.md#the-trip-to-the-sandbox) | A test |
| 7 | Build the images | `./bf build` | **Nothing** |

## Add a field to the runner's request or reply

| # | Do | Where | If you forget |
|---|---|---|---|
| 1 | Add the field | `RunRequest` or `ContainerResult`, in `launch.py` | |
| 2 | Pass it wherever code builds the type | The places that mypy names | mypy: `call-arg` |
| 3 | Check the new value | `parse_request` or `parse_reply` | A test |
| 4 | Change the two written-out lines | `test_the_two_ends_of_the_socket_agree_on_every_byte` | That test |
| 5 | For a reply, add it to `GOOD` and every `ContainerResult(...)` | `tests/` | The test file does not load |
| 6 | Build the images, then start the website again | `./bf build`, `./bf start <website-branch>` | **Nothing** |

## Add a field to the result

| # | Do | Where | If you forget |
|---|---|---|---|
| 1 | Add evidence as a field, or a decision as a `@computed_field` | `RunResult`, in `gates.py` | |
| 2 | To set it later, add a method beside `with_suspected_code` | `gates.py` | A test refuses `model_copy` elsewhere |
| 3 | List that method in `COPIES` | `tests/test_type_contracts.py` | A test names the method |
| 4 | Add the printed key | `test_successful_output_matches_base_keys` | That test |
| 5 | Update the example and the wiki | `README.md` | **Nothing** |

## Add a step action

| # | Do | Where | If you forget |
|---|---|---|---|
| 1 | Add the member | `StepAction`, in `check_spec.py` | |
| 2 | Say if it checks the page, and if it needs a name and a value | `rule_for`, in `check_spec.py` | mypy: `return` |
| 3 | Interpret it directly in Playwright | `_run_step`, in `container_entry.py` | mypy: `arg-type` |
| 4 | Tell the AI | Descriptions of `Step.action` and `Step.value`, docstring of `StepAction` | **Nothing** |
| 5 | Test it | `test_each_step_becomes_a_check_spec_step` and `test_text_from_a_report_stays_data_in_check_spec` | **Nothing** |
| 6 | Build both images and run the paid prompt checks | `./bf build`, `plan_page_steps` | **Nothing** |

Steps stay structured JSON data all the way into `container_entry.py`, so report text is never turned into code.

## Add a stop reason

| # | Do | Where | If you forget |
|---|---|---|---|
| 1 | Add the text | `NoBugReason` or `StopReason`, in `gates.py` | mypy: `return-value` |
| 2 | Return it | `_reason_without_bug` or `stop_reason` | **Nothing** |
| 3 | Add a row | `test_gate_2_gives_one_reason_to_stop` | **Nothing** |
| 4 | Add it to the diagram | [contracts.md](contracts.md#why-a-run-stops) | A test, for a `NoBugReason` |
| 5 | Add it to the wiki | [How a run can end](https://github.com/wheresdiasd/bug-finder-orchestrator/wiki/How-it-works#how-a-run-can-end) | **Nothing** |

## Smaller changes

| You change | Also change | If you forget |
|---|---|---|
| `TriageTag` | `_what_to_fix`, in `gates.py` | mypy: `return` |
| `StageName` | `_stage_error_reason` and `_stage_tier` | mypy: `return` |
| `Ending` | `outcome_for_db` in `record.py` and `_answer_text` in `save.py` | mypy: `return` |
| `RunRecord` or `FinishedRun` (`record_version = 1`) | Diagrams in [contracts.md](contracts.md#what-a-run-saves) | A test |
| `RunRecord` or `FinishedRun` (`record_version = 1`) | Downstream v1 consumers such as `wheresdiasd/bug-finder-database` (bump `record_version` for breaking changes) | **Nothing** |
| The name of a printed key | The answer types in [checks.py](../prompt_checks/checks.py) | A test |
| The name of a printed key | The README example and the wiki | **Nothing** |
| The form of a run ID | `state.py`, `RUN_ID_RE` and `bf` | **Nothing** |

## Add or edit a prompt

Never edit an old version. Old logs and traces point to it.

```mermaid
flowchart LR
    copy["Copy v5.md<br>to v6.md"] --> header["Set version: v6<br>in the header"]
    header --> text["Edit the text"]
    text --> manifest["Name v6 in<br>manifest.json"]
    manifest --> test["uv run pytest -q<br>tests/test_prompts.py"]
    test --> paid["Paid prompt checks<br>with --compare"]
```

For a new AI task, also do this:

| # | Do | Where | If you forget |
|---|---|---|---|
| 1 | Write `v1.md` with every header name in `REQUIRED_KEYS` | `src/orchestrator/prompts/<prompt ID>/` | `load_prompt` raises |
| 2 | Add the name | `PromptId`, in `prompt_checks/datasets.py` | A test |
| 3 | Add its input, expectation and answer types | The places that mypy names | mypy: `return`, `arg-type` |
| 4 | Add at least one case | `prompt_checks/datasets/<prompt ID>.jsonl` | A test |
| 5 | Add the name to the list | `test_all_registered_prompts_load_with_valid_schema_and_sections` | That test |

## Add a type case

Add a small program to `CASES` in `tests/test_type_contracts.py`. Mark each line that mypy must reject, and put the correct version beside it.

```python
"an_attempt_names_its_record": """
from src.orchestrator.stage2_schemas import Attempt

def wrong(way: Attempt) -> str:
	return way.record.outcom.value  # rejected: attr-defined

def right(way: Attempt) -> str:
	return way.record.outcome.value
""",
```

Run it with `uv run pytest -q tests/test_type_contracts.py -k <name of the case>`.

## When mypy complains

| Code | Usual fix |
|---|---|
| `call-arg`, `arg-type` | Correct the caller |
| `return` | Add the missing `case` |
| `union-attr` | Check `is not None` first |
| `operator`, `index`, `attr-defined` on an `object` | Check with `isinstance` first |
| `explicit-any` | Name the real type, or use `object` and check it |
| `comparison-overlap` | Correct the spelling |

Can you use `# type: ignore[code]` instead?

```mermaid
flowchart LR
    a{"Does a library<br>cause it?"} -->|yes| b{"One line, inside one<br>function that wraps it?"}
    b -->|yes| ok["Allowed. Name the code,<br>say why in a comment,<br>add a row to the trust table"]
    a -->|no| fix["Fix the code"]
    b -->|no| fix

    classDef stop fill:#b91c1c,stroke:#7f1d1d,color:#ffffff
    classDef good fill:#047857,stroke:#064e3b,color:#ffffff
    class fix stop
    class ok good
```

The trust table is [here](contracts.md#where-mypy-takes-a-value-on-trust). An exemption for a whole module goes in `pyproject.toml`, and only when every use has the same cause. `cast()` is always refused.
