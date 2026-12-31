# Change a contract

This page gives the steps for the common changes to a contract. [Contracts and types](contracts.md) describes each contract and names the tests that this page refers to.

Each recipe says which error guides you to the next step. Where no error does, the step says so.

## Run the checks after every step

```bash
uv run mypy
uv run ruff check src tests prompt_checks
uv run pytest -q
```

mypy checks `src/` and `prompt_checks/`, and does not check `tests/`. A test that builds a changed type fails only when it runs.

## Add a field

The steps depend on who writes the value.

### To a model answer

The model answers are `BugIntent`, `PagePlan`, `DiagnosticReport`, and `CodeCause`.

1. Add the field in `src/orchestrator/schemas.py` or `src/orchestrator/stage2_schemas.py`. Give it a `description`, because the model reads the description as its instruction.
2. Run mypy. For a field without a default, mypy names each place in `src/` and `prompt_checks/` that builds the type: `Missing named argument "<field>" for "<type>"  [call-arg]`. Add the field there.
3. Run the tests. A test that builds the type without the field fails with `Field required`. Add the field there.
4. For a field of `BugIntent` without a default, add the field to every saved case that stores an intent. Until then, the file does not load, and the error names the file and the first case.
5. If the prompt text must mention the field, [add a version of the prompt](#add-a-prompt).
6. Run the paid [prompt checks](https://github.com/wheresdiasd/bug-finder-orchestrator/wiki/Scripts#prompt-checks) for that prompt. No free check shows how the model answers the changed schema.

### To a file that the browser container writes

1. Write the key in `src/sandbox/container_entry.py`.
2. Add the field to `PageEvidence` or `ReproProof` in `src/sandbox/results.py`, with a default, because the file can be missing. For a key of `result.json`, also read the key in `_read_result_metadata` in `src/sandbox/docker_runner.py`.
3. Run `uv run pytest -q tests/test_repro_runner.py`. While only one side has the key, `test_the_reader_takes_everything_the_browser_container_writes` fails and names the key. For a key of `result.json`, add the key to the comparison in that test. For a key inside an evidence entry, add the key to the list of keys in that test.
4. To show the value to the model, add it in `_format_page_evidence` or `_what_failed` in `src/orchestrator/stage2_prompts.py`. No error reports a value that the model never sees.
5. Run `./bf build`, because the browser image holds its own copy of `container_entry.py`.

### To the runner's request or reply

1. Add the field to `RunRequest` or `ContainerResult` in `src/sandbox/launch.py`.
2. Run mypy. It names each place that builds the type: `Missing positional argument "<field>" in call to "<type>"  [call-arg]`. Add the field there.
3. For a reply field, read the new key in `parse_reply` in `src/sandbox/runner_client.py`. For a request field, check the new value in `parse_request` in `src/sandbox/runner_service.py`, and add it to the line that unpacks the four values. mypy does not report either step. The tests in `tests/test_container_safety.py` fail until both are done.
4. Change the two written-out lines in `test_the_two_ends_of_the_socket_agree_on_every_byte`. For a reply field without a default, also add the value to the sample reply `GOOD` and to every `ContainerResult(...)` in `tests/`. Find them with `grep -rn "ContainerResult(" tests`. Some are in the test parameters, so `tests/test_container_safety.py` does not load until they are correct. Then run all the tests, because stand-ins in other test files also build a reply.
5. Run `./bf build`, then `./bf start <website-branch>` again, because the runner image holds its own copy of the code.

### To a gate result

1. Add the field to `Stage2Result` in `src/orchestrator/gates.py`. A stored field holds evidence. Write a decision as a `@computed_field`, so that nobody can pass it in.
2. To set the field on an existing result, add a named method beside `with_cause`. Do not call `model_copy(update=...)` anywhere else: `test_a_changed_copy_is_only_made_inside_the_model` fails.
3. Add an entry for the method to `COPIES` in `tests/test_type_contracts.py`, with the key `Stage2Result.<method>`. Until you do, `test_every_copy_method_is_in_copies` fails and names the method. With the entry, `test_a_copy_method_changes_only_the_fields_it_names` fails on a misspelled field name inside the method: `the copy holds a name that is not a field`.
4. Run the tests. `test_successful_output_matches_base_keys` in `tests/test_stage2.py` lists the keys of the printed result. Add the key there if the result must print it.
5. If a prompt check must read the key, add it to the answer type in `prompt_checks/checks.py`.

## Add a step action

1. Add the member to `StepAction` in `src/orchestrator/stage2_schemas.py`.
2. Run mypy. It reports `Missing return statement  [return]` at `_code` in `src/orchestrator/page_steps.py`. Add a `case` there that returns one line of Playwright code. Write a value from the plan with `repr()`, as the other cases do, so that text from a report cannot become code.
3. Sort the action into the sets at the top of `page_steps.py`. No error guides this step.
	- Add it to `CHECKS` if it checks the page. A plan must end with a check.
	- Add it to `_NO_VALUE` if it takes no value. Otherwise `plan_problem` refuses every plan that uses it without a value: `'<action>' needs a value`.
	- Add it to `_NAME_OPTIONAL` if it can work without an element name.
4. Add the action to the `description` of `Step.action`, and correct the docstring of `StepAction`. If the action takes no value, also add it to the `description` of `Step.value`. The model reads all three, and no error reports a missing one.
5. Add the action to the lists in `test_each_step_is_one_line_of_the_test` and, if it takes a value, `test_text_from_a_report_cannot_become_code` in `tests/test_page_steps.py`.
6. If the prompt must explain the action, [add a version of the prompt](#add-a-prompt) `plan_page_steps`, and run its paid prompt checks.

## Add a stop reason

1. Add the text to `NoBugReason` or `StopReason` in `src/orchestrator/gates.py`. Use `NoBugReason` for a reason that means "no bug was proven".
2. Return the reason from `_reason_without_bug` or `stop_reason`. Until step 1 is done, mypy reports `Incompatible return value type  [return-value]` at that line.
3. Add a row to `test_gate_2_gives_one_reason_to_stop` in `tests/test_protections.py`. Correct each row whose reason changed.
4. Add the reason to the table in [How a run can end](https://github.com/wheresdiasd/bug-finder-orchestrator/wiki/How-it-works#how-a-run-can-end) in the wiki. No check reads the wiki.

A new `StageName` needs its own failure reason. mypy reports `Missing return statement  [return]` at `_stage_error_reason` until the stage has a `case`. Also give the stage a tier in `STAGE_TIERS` in `src/orchestrator/models.py`. No error guides that step.

## Add a prompt

### A new version of a prompt

1. Copy the active file to the next version, such as `src/orchestrator/prompts/classify_bug_diagnosis/v6.md`. Do not edit an old version, because old logs and traces refer to its hash.
2. Change the line `version:` in the header of the new file. Until you do, every load of the new version raises `Prompt metadata mismatch`.
3. Edit the text below the header.
4. Compare the two versions:

	```bash
	uv run python -m src.orchestrator.prompt_cli diff classify_bug_diagnosis v5 v6
	```

5. Name the new version in `src/orchestrator/prompts/manifest.json`.
6. Run `uv run pytest -q tests/test_prompts.py`. The test needs the five section headings in every active prompt.
7. Run the paid prompt checks with `--compare`. [Prompt checks](https://github.com/wheresdiasd/bug-finder-orchestrator/wiki/Scripts#prompt-checks) in the wiki gives the command.

### A prompt for a new AI task

1. Write `src/orchestrator/prompts/<prompt ID>/v1.md`. The header needs the six names in `REQUIRED_KEYS` in `src/orchestrator/prompt_registry.py`, and `stage` must be a value of `StageName`.
2. Add the prompt to `manifest.json`.
3. Run the tests. Two tests fail, because each lists the four prompt names: `test_all_registered_prompts_load_with_valid_schema_and_sections` and `test_every_place_that_lists_the_prompts_lists_the_same_four`. Add the name to the first test.
4. Add the name to `PromptId` in `prompt_checks/datasets.py`.
5. Run mypy, and repeat until it passes. It reports each place that needs a branch for the new prompt, in this order:
	- `Argument 1 to "unsupported" has incompatible type` in `read_inputs` and `read_expected`. Write an input type and an expectation type, and add a `case` to each function.
	- `Missing return statement` in `check_case` in `prompt_checks/checks.py` and in `run_check_target` in `prompt_checks/targets.py`. Write an answer type and a check function, and add a `case` to each function.
6. Add `prompt_checks/datasets/<prompt ID>.jsonl` with at least one case.
7. Run the tests again.

## Add a case to tests/test_type_contracts.py

A case shows that mypy rejects one realistic mistake. Add a case when you add a type that exists to prevent a mistake.

1. Add an entry to `CASES`. The key is the promise, written as a name. The value is a small program.
2. End each line that mypy must reject with `# rejected: <error code>`. A case needs at least one such line.
3. Beside each wrong function, write the right one. mypy must accept every unmarked line, so the right function shows that the type does not refuse correct code.

	```python
	"a_way_result_names_its_proof": """
	from src.orchestrator.stage2_schemas import WayResult

	def wrong(way: WayResult) -> str:
		return way.proof.outcom.value  # rejected: attr-defined

	def right(way: WayResult) -> str:
		return way.proof.outcome.value
	""",
	```

4. Run one case by a part of its name:

	```bash
	uv run pytest -q tests/test_type_contracts.py -k a_way_result
	```

5. Read the failure. It shows the line, what mypy said, and the code that mypy gave.
	- `assert 'attr-defined' == 'arg-type'` means that mypy rejects the line with another code than the mark. Correct the mark.
	- `mypy: no error` means that mypy accepts a line that you marked. The type does not prevent the mistake.

While mypy reports an error in `src/` or `prompt_checks/`, every case fails with `mypy said something outside the cases`. Make `uv run mypy` pass first.

## When mypy complains

Read the code in square brackets at the end of the message, then change the code so that the checker can see what is true.

| Code | Usual cause | What to do |
|---|---|---|
| `call-arg`, `arg-type` | A caller passes a wrong name or a wrong type | Correct the caller |
| `return` | A `match` has no branch for a new value | Add the branch |
| `union-attr` | A value can be `None` | Check `is not None` first |
| `operator`, `index`, `attr-defined` on an `object` | The code uses a value before it checks what the value is | Check with `isinstance` first |
| `explicit-any` | The code names the type `Any` | Name the real type. For a value from outside, use `object` and check it |
| `comparison-overlap` | A comparison with text that the type does not list | Correct the spelling |

Three ways to silence the checker are refused:

- `cast(...)` fails the ruff check with the code `TID251`.
- A bare `# type: ignore` fails mypy: `ignore-without-code`.
- A `# type: ignore[...]` that hides nothing fails mypy: `unused-ignore`.

Never weaken a test, or change `Any` to `object` without a check, to make an error go away.

## When an exemption is allowed

An exemption is a `# type: ignore[<code>]` on one line, or an override block in `pyproject.toml`. It is allowed only when all four of these are true:

- A library, not our code, causes the error. For example, the library has no types, or types a value as `Any`.
- The exemption names one error code.
- The exemption is on one line of one function that wraps the library. An override block in `pyproject.toml` is for a whole module only when every use in that module has the same cause.
- A comment beside the exemption says why.

After you add one, add a row to the table in [Where mypy takes a value on trust](contracts.md#where-mypy-takes-a-value-on-trust).
