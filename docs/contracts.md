# Contracts and types

A contract is what one part of the bug finder promises another part about the data it hands over. This page lists every contract, in the order of a run. To change one, follow [Change a contract](change-a-contract.md).

The field lists are in the code. Each section links to the file and says only what the code cannot say.

## How to read a section

Each section answers the same six questions.

- **Type.** The class or type that carries the data, and its file.
- **Produced by.** The code that builds the value.
- **Checked.** Where the value is checked, and what holds the promise.
- **Read by.** The code that uses the value.
- **When wrong or missing.** What a person sees.
- **Change together.** What must change on the other side when you change one side.

## What holds a promise

A promise is held in one of three ways. A section names the way for each promise.

| Held by | Meaning | You see a broken promise |
|---|---|---|
| mypy | `uv run mypy` rejects the mistake. The code never runs | Before a commit, and in every pull request |
| A test | A named test in `tests/` fails | When you run `uv run pytest -q`, and in every pull request |
| A run-time check | The code raises an error, or refuses the value, while it runs | Only in a run that meets the wrong value |

mypy checks `src/` and `prompt_checks/`. mypy does not check `tests/`. The settings are under `[tool.mypy]` in [pyproject.toml](../pyproject.toml). Three of them matter most:

- `strict = true` refuses a function without types.
- `disallow_any_explicit = true` refuses the type `Any`, which turns the checker off for a value.
- The pydantic plugin, with `init_typed` and `init_forbid_extra`, checks the names and the types of the arguments when code builds a pydantic model.

[tests/test_type_contracts.py](../tests/test_type_contracts.py) shows each promise that mypy holds. Each case there is a small program with a wrong line that mypy must reject, beside the right line that mypy must accept. This page names a case as "the type case `<name>`".

## Who hands what to whom

The diagram follows one report. An arrow names the type that one file hands to the next. Two things are left out to keep the diagram small:

- `stage2_repro.py` runs steps 2 to 5 in order and passes each value on.
- `reproduce.py` passes the script to `docker_runner.py`, takes the proof back, and wraps the proof in a `WayResult`.

```mermaid
flowchart TD
    cli["cli.py"] -->|"BugReportInput"| read["stage1_intent.py"]
    read -->|"BugIntent"| plan["reproduce.py"]
    plan -->|"PagePlan"| steps["page_steps.py"]
    steps -->|"ValidatedScript"| client["docker_runner.py"]
    client -->|"RunRequest"| runner["runner_service.py"]
    runner -->|"repro.py"| browser["container_entry.py"]
    runner -->|"ContainerResult"| client
    browser -->|"result files"| client
    client -->|"ReproProof"| judge["classify.py"]
    judge -->|"DiagnosticReport"| search["investigate.py"]
    search -->|"ConfirmedCause"| gates["gates.py"]
    gates -->|"Stage2Result"| cli
```

## The contracts of a run

### Report

- **Type.** `BugReportInput` in [schemas.py](../src/orchestrator/schemas.py). `create_initial_state` in [state.py](../src/orchestrator/state.py) puts it in a `SharedState`, the dictionary that every stage receives.
- **Produced by.** `main` in [cli.py](../src/orchestrator/cli.py), from `--text` and `--image`.
- **Checked.** A run-time check: `validate_report_input` in [inputs.py](../src/orchestrator/inputs.py) runs inside Stage 1, before the model call. The check refuses empty text, a screenshot path that is not a file, and a file name that is not PNG, JPEG, GIF, or WEBP. mypy checks the key names and the value types of `SharedState`.
- **Read by.** Stage 1 reads the whole report. The plan and the judgement stages read `state["report"].text`.
- **When wrong or missing.** Stage 1 writes a `stage_failed` event and raises. The command ends with a Python error and prints no JSON.
- **Change together.** The screenshot check reads only the file name. `encode_image_block` trusts that check and reads the file without a check of its own.

`SharedState` also holds the run ID, which is 12 characters from `0` to `9` and `a` to `f`. The runner accepts only an ID of that form, which `RUN_ID_RE` in [runner_service.py](../src/sandbox/runner_service.py) spells. The two places spell the form separately, and nothing compares them. Through the runner, a run ID of another form gives every browser test the outcome `env_error`, with the error `Runner refused: bad run_id`.

### Intent

- **Type.** `BugIntent` in [schemas.py](../src/orchestrator/schemas.py).
- **Produced by.** The model, in `run_stage1` in [stage1_intent.py](../src/orchestrator/stage1_intent.py). The stage stores the answer in `state["intent"]`.
- **Checked.** A run-time check: every model answer enters through `ask` in [models.py](../src/orchestrator/models.py). `ask` raises `RuntimeError` when the model gives no answer, and parses the answer against the schema. mypy holds that `ask` returns the schema it was given, shown by the type case `ask_returns_the_schema_it_was_given`. A test holds both run-time behaviours: `test_ask_parses_the_answer_and_refuses_none`. The error names the stage and the schema, as in `Reproduce stage returned no structured PagePlan.` `test_a_model_error_ends_the_run_as_failed` and `test_cli_keeps_proven_bug_when_code_search_fails` hold that text for the three Stage 2 answers.
- **Read by.** `Stage1Result` in [gates.py](../src/orchestrator/gates.py). The three later stages put the intent in their prompts as JSON. The saved prompt checks store an intent in the inputs of each later prompt.
- **When wrong or missing.** No answer, or an answer that does not fit the schema, fails Stage 1 as for a wrong report. A Stage 2 function that finds `state["intent"]` empty raises `ValueError`. mypy does not hold that promise. See [What the types do not promise](#what-the-types-do-not-promise).
- **Change together.** The model receives the field names, the types, and the `description` texts of `BugIntent` as its instructions for the answer. A changed description is a changed prompt, and only the paid [prompt checks](testing.md#scoring-the-ai) show the effect. A renamed field also breaks every saved case that stores an intent. `test_all_check_datasets_load_with_unique_ids_and_valid_schemas` fails then.

The three other model answers, `PagePlan`, `DiagnosticReport`, and `CodeCause`, enter through `ask` too, and their descriptions are also instructions to the model. No saved case stores one of these three answers, so the test of the saved cases does not report a renamed field.

### Plan

- **Type.** `PagePlan` in [stage2_schemas.py](../src/orchestrator/stage2_schemas.py), made of `WayIn`, `Step`, and `StepAction`.
- **Produced by.** The model, in `make_plan` in [reproduce.py](../src/orchestrator/reproduce.py).
- **Checked.** `ask` checks the shape. Then `plan_problem` in [page_steps.py](../src/orchestrator/page_steps.py) checks the content at run time. A plan needs one to five ways in, and each route must be a path on this website. Each way must end with a check. Each step must use an element name from the feature map, and a value where its action needs one. `make_plan` sends a plan with a problem back to the model once, with the problem.
- **Read by.** `write_script` in `page_steps.py` turns each way in into one browser test. The `stage_completed` event of the reproduce stage holds the plan.
- **When wrong or missing.** No answer raises `RuntimeError` and fails the reproduce stage. Two plans that cannot run end the run with `stop_reason` `nothing_was_run`, and `not_tested_because` holds the last problem. A plan that says `cannot_test` and has no way in ends the run the same way.
- **Change together.** A new `StepAction` needs a branch in `_code`, and mypy reports a missing return until it has one. mypy does not look at the sets `CHECKS`, `_NAME_OPTIONAL`, and `_NO_VALUE`, or at the description of `Step.action` that the model reads. `write_script` must write each step as one line, because `_sort_result` in `reproduce.py` finds the failed step by its line number. `test_each_step_is_one_line_of_the_test` holds that promise for the actions it lists. The limit of five ways in, used twice, must fit the runner's limit of 10 attempts. `test_a_corrected_plan_still_fits_in_the_runner_limit` holds that promise.

### Page test request

The request has two forms. Inside the bug finder it is a checked script. On the way to the runner it is one line of JSON.

**The checked script**

- **Type.** `ValidatedScript` in [script_validator.py](../src/sandbox/script_validator.py). It is text that passed the safety rules. `RunnerFn` in `reproduce.py` is the type of a function that runs one.
- **Produced by.** `write_script`. No other code in `src/` builds one.
- **Checked.** The constructor runs the safety rules and raises `InvalidScriptError`. mypy refuses plain text where a `ValidatedScript` is needed, and refuses a runner function with other arguments, shown by the type case `a_browser_runner_takes_address_folder_and_checked_script`. `run_in_docker` checks the type again at run time and raises `TypeError`. `test_sandbox_accepts_only_validated_scripts` holds the run-time check.
- **Read by.** `run_in_docker` in [docker_runner.py](../src/sandbox/docker_runner.py).

**The line to the runner**

- **Type.** `RunRequest` in [launch.py](../src/sandbox/launch.py). Its field names are the JSON keys, in that order.
- **Produced by.** `request` in [runner_client.py](../src/sandbox/runner_client.py). It takes the run ID and the attempt number from the path `<run ID>/attempt_<number>`.
- **Checked.** A run-time check: `parse_request` in [runner_service.py](../src/sandbox/runner_service.py) accepts exactly the four keys and the action `run`. The run ID must have the form that [Report](#report) describes. The attempt must be from 1 to 10, and the script at most 64 KiB. `parse_request` returns the run ID as a `RunId`. mypy refuses plain text where a `RunId` is needed, so only a checked ID can name a folder. The type case `only_a_checked_run_id_names_a_folder` shows it.
- **Read by.** `prepare_attempt` writes the script to `repro.py` in a new attempt folder. `_run_test` starts the browser container with the runner's own settings.
- **When wrong or missing.** The runner answers `{"refused": "<reason>"}` and runs nothing. `run_in_docker` turns that answer into a proof with the outcome `env_error`, and the reason is in `error`. The runner refuses in the same way when the attempt folder exists, the disk is nearly full, or the website copy does not restart.
- **Change together.** The bug finder image and the runner image each hold a copy of `launch.py`, so build both images again after a change. `test_the_two_ends_of_the_socket_agree_on_every_byte` compares each end with one written-out line, so neither end can rename or reorder a key alone. The runner code may import only the standard library. `test_the_runner_and_its_client_need_only_the_standard_library` holds that promise.

Three settings must be the same in both containers, and only [compose.yaml](../compose.yaml) holds that promise:

- `BF_RUNNER_SOCKET` is the socket that both ends use.
- `BF_RUNS_DIR` is the folder that the runner writes and the bug finder reads. If the two differ, the bug finder finds no `result.json`, and every proof is `env_error`.
- `BF_TARGET_URL` is the address under test. The runner tests its own value. `run_in_docker` raises `ValueError` when `--target-url` differs from the bug finder's value.

### Runner reply

- **Type.** `ContainerResult` in [launch.py](../src/sandbox/launch.py), or the one-key object `{"refused": "<reason>"}`. The name of that key is the constant `REFUSED`.
- **Produced by.** `_run_with_heartbeat` in `launch.py`. The runner keeps only the last 8,000 characters of `stdout` and of `stderr`, then sends the fields as one line of JSON.
- **Checked.** A run-time check: `parse_reply` in [runner_client.py](../src/sandbox/runner_client.py) is the only place that reads the reply's keys. It reads the exit code the way `int()` does. It reads `stdout` or `stderr` that is not text as empty text. A `timeout_error` that is not `null` always means that the test was stopped.
- **Read by.** `run_in_docker`.
- **When wrong or missing.** A refusal, an unreachable runner, a reply that is not JSON, and a reply over 256 KiB raise `RunnerError`. `run_in_docker` turns `RunnerError` into a proof with the outcome `env_error`. A reply without one of the four keys raises `KeyError`, and an exit code that `int()` cannot read raises `ValueError` or `TypeError`. `run_in_docker` does not catch those three, so the reproduce stage fails.
- **Change together.** mypy checks the field names where code uses a `ContainerResult`, shown by the type case `a_runner_reply_is_read_by_its_field_names`. `parse_reply` spells the four keys as text, which mypy cannot check. The byte-for-byte test named under [Page test request](#page-test-request) holds them. `test_an_odd_runner_reply_still_gives_a_result` and `test_a_reply_that_cannot_be_read_fails_as_before` hold the reading of odd replies.

### Result files

- **Type.** Files in the folder `artifacts` of an attempt. No class describes them. [How it works](https://github.com/wheresdiasd/bug-finder-orchestrator/wiki/How-it-works#the-run-folder) in the wiki lists the files.
- **Produced by.** [container_entry.py](../src/sandbox/container_entry.py), which runs alone in the browser container. It cannot import `src`, so it shares no code with the reader. The file names and the keys are written once in the writer and once in the reader.
- **Checked.** A run-time check, in `docker_runner.py`. Every file is read through [safe_results.py](../src/sandbox/safe_results.py), which refuses a link, anything that is not a regular file, and a JSON file over 2 MiB. `_load_json` then trims long text and long lists. The reader is tolerant on purpose: a missing, partial, or odd file gives an empty value and never raises, because the browser test controls these files.
- **Read by.** `run_in_docker` builds the proof from them. People read them in the run folder.
- **When wrong or missing.** A `result.json` that is missing, or whose `exit_code` differs from the exit code of the container, gives the outcome `env_error`. A missing evidence file gives an empty list or no page evidence. A `page_evidence.json` that does not fit `PageEvidence` is dropped whole.
- **Change together.** `test_the_reader_takes_everything_the_browser_container_writes` runs the real writer in a real browser and then the real reader. A file name, a key, or a shape that changes on one side alone fails there. The test also lists the keys of every evidence entry, so a key that the writer renames fails there, even when no code reads that key by name. The browser image holds its own copy of `container_entry.py`, so build the image again after a change.

One entry of evidence, such as one failed network call, is a `JsonObject`: a dictionary whose values have the type `object`. mypy refuses the use of a value before the code checks what it is, shown by the type case `an_evidence_value_is_checked_before_use`. mypy cannot check the key names inside an entry. See [What the types do not promise](#what-the-types-do-not-promise).

### Proof

- **Type.** `ReproProof` in [results.py](../src/sandbox/results.py), with `ReproOutcome`, `BoundaryType`, and `PageEvidence`. `WayResult` in [stage2_schemas.py](../src/orchestrator/stage2_schemas.py) wraps one proof with the label of the way in, its steps, and the number of the failed step.
- **Produced by.** `run_in_docker`. [Exit code and proof contract](vps-sandbox-design.md#4-exit-code-and-proof-contract) lists the exit codes and the outcomes.
- **Checked.** mypy checks the names and the types of the constructor's arguments, shown by the type case `a_model_constructor_checks_names_and_types`. pydantic checks the values at run time. `WayResult` refuses a `failed_step` that is not the position of one of its steps. `test_a_failed_step_is_the_position_of_one_of_the_steps` holds that promise.
- **Read by.** `_sort_result` in `reproduce.py` and [failure_sorting.py](../src/orchestrator/failure_sorting.py) correct the outcome. The gates read `proof.outcome`. [stage2_prompts.py](../src/orchestrator/stage2_prompts.py) shows the error and the evidence to the model. A number in the page evidence that JSON cannot hold, such as `1e999`, is shown as `null`. `test_a_number_too_large_for_json_reaches_the_judge_as_null` holds that promise.
- **When wrong or missing.** A test that could not start, was stopped, or was refused still gives a proof. Its outcome is `env_error`, and `error` says why.
- **Change together.** Change a field of a proof only through its named methods: `numbered`, `with_outcome`, and `blocked_at`. mypy checks the arguments of those methods, shown by the type case `a_copy_names_a_real_field_with_its_own_type`. Inside a method, the field name is text that mypy cannot check. `test_a_copy_method_changes_only_the_fields_it_names` holds it for each method in the list `COPIES`, and `test_every_copy_method_is_in_copies` holds that the list is complete. `test_a_changed_copy_is_only_made_inside_the_model` refuses `model_copy(update=...)` anywhere else in `src/` and `prompt_checks/`, because that call accepts any name and any value.

`state["repro_history"]` holds every `WayResult` of the run as JSON. Its length gives the next attempt number, so both rounds of a run number their attempts in one sequence.

### Judgement

- **Type.** `DiagnosticReport` in [stage2_schemas.py](../src/orchestrator/stage2_schemas.py), with `ProofMatch` and `TriageTag`.
- **Produced by.** The model, in `run_classify` in [classify.py](../src/orchestrator/classify.py). The model is asked only when the result that decides the run is a failed step. Every other result is a fact, and the judgement stays empty.
- **Checked.** `ask` checks the shape. pydantic checks that `confidence` is from 0 to 1.
- **Read by.** `Stage2Result` reads `triage_tag` and `proof_match`. `evidence_summary` goes to the planner when the steps are corrected, and to the code search. No gate reads `confidence`.
- **When wrong or missing.** No answer raises `RuntimeError` and fails the classify stage. A failed step without a judgement gives the `stop_reason` `not_judged`.
- **Change together.** The gates sort each `TriageTag` with the sets `CODE_BUG_TAGS` and `SETUP_TAGS` in `gates.py`. A tag in neither set gives `not_a_code_bug`, and nothing reports a new tag that is in neither. `DiagnosticReport` must never hold the path of the script that ran. `test_only_the_sandbox_says_which_script_ran` holds that promise.

### Cause

- **Type.** `CodeCause` is the model's answer. `ConfirmedCause` is the same data after the quote check. Both are in [stage2_schemas.py](../src/orchestrator/stage2_schemas.py), and both have the same JSON.
- **Produced by.** The model answers with a `CodeCause` in `run_investigate` in [investigate.py](../src/orchestrator/investigate.py). `_confirmed` keeps only the places whose quoted line is in the named file, and returns a `ConfirmedCause`. A quote must be at least 10 characters, and the file must be a source file inside the website's repository.
- **Checked.** mypy refuses a `CodeCause` where `Stage2Result` needs a `ConfirmedCause`, shown by the type case `a_model_answer_is_not_a_confirmed_cause`. pydantic refuses it again at run time. `test_only_the_quote_check_builds_a_confirmed_cause` holds that no file in `src/` or `prompt_checks/` builds a `ConfirmedCause`, except `_confirmed`.
- **Read by.** `Stage2Result.guilty_files`, and through it `stop_reason`.
- **When wrong or missing.** When no quote can be confirmed, the model is told why and asked once more. A cause without a confirmed quote gives the `stop_reason` `code_not_found`. An error in the search gives `code_search_failed`, and the result keeps the proof and the judgement.
- **Change together.** The search agent hands back each step as an `object`. `_step_messages` checks the step at run time and raises `TypeError` when the step is not a list of messages. mypy holds that the code reads a step only after that check, shown by the type case `the_search_agent_takes_a_model_and_gives_steps_to_check`.

### Gate result

- **Type.** `Stage1Result` and `Stage2Result` in [gates.py](../src/orchestrator/gates.py). `StopReason` lists every value of `stop_reason`.
- **Produced by.** `run_stage1` builds the first. `run_classify` builds the second from the browser results and the judgement. `run_stage2` in [stage2_repro.py](../src/orchestrator/stage2_repro.py) adds to it through named methods such as `with_cause` and `stopped_by`.
- **Checked.** A gate result holds evidence, and calculates each decision from it. A decision passed in as an argument is refused at run time. `test_a_decision_cannot_be_passed_in` holds that promise. mypy refuses a reason that `StopReason` does not list, and a comparison with a misspelled reason, shown by the type case `a_stop_reason_is_one_of_the_listed_reasons`. `test_gate_2_gives_one_reason_to_stop` holds the reason for each kind of evidence.
- **Read by.** `run_stage2` reads `wrong_steps_because` and `bug_proven` to choose the next step. `cli.py` prints the result. The prompt checks read the printed JSON.
- **When wrong or missing.** A stage that fails after a judgement exists is stored in `stage_error`. The `stop_reason` then names the stage, and `status` is `failed`. `test_stage_error_never_looks_like_full_success` holds that promise. `_stage_error_reason` needs a branch for each `StageName`, and mypy reports a missing return when a stage has none.
- **Change together.** The JSON does not hold `ways` and `other_round_ways`, so a `Stage2Result` cannot be read back from its own JSON. Three readers know the JSON key names: the answer types in [checks.py](../prompt_checks/checks.py), the table in [How a run can end](https://github.com/wheresdiasd/bug-finder-orchestrator/wiki/How-it-works#how-a-run-can-end) in the wiki, and the example in the [README](../README.md#what-you-get). `test_every_check_can_read_what_its_stage_really_answers` holds the first reader. Nothing holds the other two. `test_successful_output_matches_base_keys` holds the set of keys that a run without a stage error prints.

### Event log and printed result

**The event log**

- **Type.** One JSON object on each line, with the keys `ts`, `run_id`, `stage`, `event`, and `payload`. `EventLogger` in [event_logger.py](../src/orchestrator/event_logger.py) writes it. `EventType` lists the three stage events.
- **Produced by.** Each stage, through `log_stage`. `log_usage` adds one line with the stage `run` and the event `usage` when the command ends, also after a failure.
- **Checked.** mypy holds that code in `src/` names the stage with a `StageName`. mypy also holds that a payload has only values that JSON can store. The type case `a_log_line_names_a_stage_and_holds_only_json` shows both. At run time the logger hides keys in every line before it writes. `test_event_log_hides_keys` holds that promise.
- **Read by.** People. `./bf run` saves the events with the rest of the error output in `var/logs/`. No code reads the log.
- **When wrong or missing.** Without `--log-file`, nothing is logged. When the log cannot be written, the logger prints one warning and the run goes on.
- **Change together.** Each stage builds its payload by hand. mypy checks that the payload is JSON, not which keys it has.

**The printed result**

- **Type.** JSON on standard output. It is the JSON of the `Stage1Result` alone when the report is not a bug or the command has no `--repo-path`. Otherwise it is an object with `run_id`, `stage1`, and `stage2`.
- **Produced by.** `_run_pipeline` and `main` in [cli.py](../src/orchestrator/cli.py).
- **Checked.** mypy checks that the value is JSON. The key names come from the gate results.
- **Read by.** People, and `./bf run`, which passes the exit code on.
- **When wrong or missing.** The exit code is 1 when the run's status is `failed`, and 0 otherwise. An error that leaves a stage before a judgement exists ends the command with a Python error and no JSON. Missing keys end the command with one message and no Python error.

## The contracts around a run

### Prompt files

- **Type.** `PromptSpec` in [prompt_registry.py](../src/orchestrator/prompt_registry.py). A prompt is the file `prompts/<prompt ID>/<version>.md`, with a header between two `---` lines. [manifest.json](../src/orchestrator/prompts/manifest.json) names the active version of each prompt.
- **Produced by.** `load_prompt`, each time a stage starts.
- **Checked.** A run-time check, in `load_prompt`. It raises in each of these cases:

	- The manifest does not name the prompt, or the file is missing.
	- The header lacks one of the names in `REQUIRED_KEYS`, or the body is empty.
	- The header's `id` and `version` differ from the path.
	- The header has a line named `body`, `path`, or `content_hash`. The loader sets those three fields itself. `test_a_header_line_named_as_a_field_the_loader_sets_is_refused` holds that case.

	`test_all_registered_prompts_load_with_valid_schema_and_sections` loads every active prompt, and also checks the five section headings and the stage name.
- **Read by.** Each stage sends `body` to the model. `stamp_prompt_metadata` writes the prompt's ID, version, and hash to the `stage_started` event and to the LangSmith run.
- **When wrong or missing.** The stage raises before it logs or asks a model.
- **Change together.** The hash is calculated from the body, so an edit to an old version changes the hash that old logs and traces refer to. The header lines `stage` and `output_schema` are text. Nothing compares them with the stage that loads the prompt or with the schema that stage asks for.

`_Args` in [prompt_cli.py](../src/orchestrator/prompt_cli.py) states the types of the prompt command's arguments. `test_the_prompt_commands_store_exactly_the_arguments_they_declare` holds that its names match the parser.

### Saved prompt checks

- **Type.** `CheckCase` in [datasets.py](../prompt_checks/datasets.py) is one line of `prompt_checks/datasets/<prompt ID>.jsonl`. `PromptId` lists the four prompt names. Each prompt has its own input type and its own expectation type in that file, and its own answer type in [checks.py](../prompt_checks/checks.py).
- **Produced by.** A person writes a case. `run_check_target` in [targets.py](../prompt_checks/targets.py) produces the answer by running the stage.
- **Checked.** A run-time check: `load_dataset` reads every case with `read_inputs` and `read_expected`. One case that does not fit its prompt stops the whole file from loading, and the error names the file and the case. A misspelled name, at any depth, does not fit. An optional expectation given as `null` does not fit either: leave the name out. `main` in [run_checks.py](../prompt_checks/run_checks.py) loads the prompt file and the cases of every chosen prompt before the first model run. `test_a_wrong_case_in_the_last_file_stops_the_run_before_any_model_call` holds that promise. mypy holds that every prompt name has a branch, shown by the type case `a_prompt_name_is_one_of_the_listed_names_and_each_has_a_branch`.
- **Read by.** `check_case` scores an answer against the expectation.
- **When wrong or missing.** An answer without a name that the check reads is an error for that case, not a score. `test_an_answer_without_a_name_the_check_reads_is_an_error_not_a_score` holds that promise. In a local run, an error in one case fails that case, and the command still exits with 0.
- **Change together.** A saved case stores a `BugIntent`, and some store a `ReproProof` or a `PageEvidence`. A renamed field in one of those types breaks the cases that store it. `test_every_place_that_lists_the_prompts_lists_the_same_four` holds that `PromptId`, the manifest, the dataset files, and the command's choices list the same names.

Cases already in LangSmith are never deleted by the sync. `check_case` therefore allows a name that it does not read, and `load_dataset` does not.

### Settings and keys

- **Type.** Text in the environment. Three places give it a type: `StageName` and `Tier` in [models.py](../src/orchestrator/models.py), `Settings` in [runner_service.py](../src/sandbox/runner_service.py), and `GOOGLE_KEYS` in [keys.py](../src/orchestrator/keys.py).
- **Produced by.** `compose.yaml` and `config/models.env` for the containers. The shell or `.env` for a run without containers. [Model hosting and routing](tech-stack.md#model-hosting-and-routing) gives the order in which a model setting is looked up.
- **Checked.** mypy holds that `get_model` takes a `StageName` and not text, shown by the type case `a_stage_keeps_its_signature_under_tracing`. mypy holds that the runner reads only a setting that `main` loads, shown by the type case `the_runner_reads_only_a_setting_that_main_loads`. Everything else is a run-time check: `load_keys` stops the command when `BF_KEY_SOURCE` is not `google` or `env`, and never tries the other source. The tests in [tests/test_keys.py](../tests/test_keys.py) hold each way that loading the keys can stop.
- **Read by.** The model and tracing libraries read the keys from the environment of the process.
- **When wrong or missing.** A missing key source, certificate, or key stops the command with one message, before any stage runs. A missing runner setting stops the runner when it starts. A model whose provider has no key fails in the first stage that needs the model, with `ValueError` or the provider library's own error.
- **Change together.** `STAGE_TIERS` in `models.py` gives each stage its tier. mypy refuses a key there that is not a `StageName`, and a tier that `Tier` does not list. `get_model` raises `ValueError` for a stage that is not in it, and mypy does not report a `StageName` that is missing there.

### Tracing

- **Type.** `traced` in [tracing.py](../src/orchestrator/tracing.py) records a function as a LangSmith run. `redact_trace` hides keys and screenshots in everything that goes to LangSmith.
- **Produced by.** Every stage function is wrapped with `traced`. The import of `src.orchestrator` or `prompt_checks` installs the redaction.
- **Checked.** mypy holds that a traced function keeps its own arguments, shown by the type case `a_stage_keeps_its_signature_under_tracing`. mypy holds that a value is turned into plain JSON before its keys are hidden, shown by the type case `a_trace_is_serialized_before_its_keys_are_hidden`. The installation is a run-time check: it raises `RuntimeError` at import when the installed LangSmith is not from 0.18.0 to 0.18.3, or lacks a function that the redaction replaces.
- **Read by.** LangSmith.
- **When wrong or missing.** When the redaction itself fails, nothing is sent unredacted. `test_redaction_failure_is_fail_closed_and_sends_no_raw_bytes` holds that promise.
- **Change together.** The redaction replaces functions inside LangSmith. mypy compares each replacement with the installed LangSmith version only. The comment at the top of `tracing.py` lists what the redaction does not cover.

`hide_secrets` in [redaction.py](../src/orchestrator/redaction.py) returns an `object`, because a number that spells a key comes back as text. Use `hide_secrets_in_text` for text. The type case `a_copy_with_keys_hidden_is_not_the_type_that_went_in` shows the mistake.

## Where mypy takes a value on trust

Each line below turns one mypy error off, for one line or one module. Each has a comment in the code with the reason.

| Where | Error code | Reason |
|---|---|---|
| `tracing.traced` | `return-value` | LangSmith types a traced function as one that takes anything. The line gives the function its own arguments back |
| `tracing._replace_request_with_retries` | `explicit-any` | The replacement passes on arguments that it never reads |
| `tracing._replace_request_with_retries` | `method-assign` | mypy refuses every assignment to a method, and the replacement is the purpose |
| `repo_agent.create_repo_agent` | `explicit-any` | LangChain gives a list of middleware no common type without `Any` |
| `keys._sign_in` | `no-untyped-call` | One function of google-auth has no types |
| `launch._keep_tail` | `attr-defined` | The standard library's types leave out `read1` on a process pipe |
| `pyproject.toml`, for `src.orchestrator.gates` | `prop-decorator` | mypy refuses pydantic's `@computed_field` above `@property` |
| `pyproject.toml`, for `langsmith.*` | `implicit_reexport = true` | LangSmith does not mark the names that it offers |

To list the lines again, run `grep -rn "type: ignore" src prompt_checks` and read the `[[tool.mypy.overrides]]` blocks in `pyproject.toml`.

## What the types do not promise

- **A stage called without an intent.** `state["intent"]` may be empty, and mypy accepts a call to a Stage 2 function then. Each of those functions raises `ValueError` at run time.
- **A misspelled evidence key.** `entry.get("visble")` passes mypy and reads as "not there". The test named under [Result files](#result-files) holds the keys that the writer writes. It finds a misspelled key in the reader only when the test runs the line that reads the key.
- **A `ConfirmedCause` built by hand.** mypy accepts `ConfirmedCause(causes=...)` anywhere. A test refuses the name in `src/` and `prompt_checks/`, also after a module name, as in `stage2_schemas.ConfirmedCause`. The test does not look in `tests/`. It does not find a `ConfirmedCause` that pydantic builds from plain data, as in `Stage2Result.model_validate({"cause": {...}})`. Inside `_confirmed`, nothing checks that each quote went through the quote check.
- **That a confirmed quote is the cause.** The quote check proves that the line is in the file. It does not prove that the line causes the failure.
- **A `RunId` built by hand.** mypy stops plain text, but any code can write `RunId("x")`. Only `parse_request` should.
- **The keys of a log payload, and the keys of the runner's reply** in `parse_reply`. Both are text. A test holds the reply's keys. The tests read only a few payload keys, such as `traceback`, so most misspelled payload keys go unreported.
- **The sets that sort an enum.** mypy does not report a new `StepAction` that is missing from `CHECKS`, a new `TriageTag` that is missing from `CODE_BUG_TAGS`, or a new `StageName` that is missing from `STAGE_TIERS`.
- **The effect of a schema change on a model.** The types hold that the code and the schema agree. Only the paid prompt checks show whether the model still answers well.
- **Anything in `tests/`.** mypy does not check the tests, so a stand-in there can keep an old shape after the code changes. The test then fails at run time, or passes for the wrong reason.
- **The shapes of other libraries.** mypy compares our code with the installed versions of LangChain, LangGraph, LangSmith, and Playwright. After an upgrade, run mypy and the tests again.
