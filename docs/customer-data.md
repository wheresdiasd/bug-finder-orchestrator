# Customer data and saved run records

<!-- Not in our code: PostgreSQL -->

Every `./bf run` saves one immutable `RunRecord` v1 JSON file in `var/records/<run_id>.json`. Database persistence lives outside this repository in the separate private repository `wheresdiasd/bug-finder-database`.

| Path or repo | Written by | Holds | Shared with database repo? |
| --- | --- | --- | --- |
| `$BF_CUSTOMER_DIR/customer` | Operator (default `~/.config/bug-finder-customer/customer`) | One lowercase customer slug (`^[a-z0-9][a-z0-9_-]{0,62}$`) | Value is copied into each record's `place.customer` |
| `var/current-site.json` | `./bf start <website-branch>` | `application`, `app_commit`, and `site_tag` of the running site | `application` and `app_commit` are copied into `place` |
| `var/records/<run_id>.json` | `recorder` container ([save.py](../src/records/save.py)) | One immutable `RunRecord` (`record_version: 1`) | Yes, read-only input contract for `wheresdiasd/bug-finder-database` |
| `var/runs/<run_id>/` | `runner` and browser `sandbox` | Attempt scripts and evidence files (`trace.zip`, `failure.png`, `page_evidence.json`) | Referenced by relative path and SHA-256 in `RunRecord.files` |
| `wheresdiasd/bug-finder-database` | Separate private repository | Neon PostgreSQL client (`psycopg`), migrations, and upload worker | Consumes `var/records/` using its own Google Secret Manager identity |

## What `var/records/<run_id>.json` holds

Each file is one JSON line matching `RunRecord` in [record.py](../src/records/record.py). See [What a run saves](contracts.md#what-a-run-saves) for the full class diagrams.

| Field | Type | Meaning |
| --- | --- | --- |
| `record_version` | `1` | Schema version of the public handoff contract |
| `run_id` | 12 lowercase hex chars | Chosen by `./bf run`; matches the filename `<run_id>.json` and `var/runs/<run_id>/` |
| `place` | `Place` | `customer`, `application`, and `app_commit` for the run |
| `report` | Text | Exact bug report text given to `./bf run` |
| `started_at` | `UtcTime` | ISO 8601 timestamp with UTC offset recorded by `./bf run` |
| `finished` | `FinishedRun` or `NoAnswer` | Full pipeline outcome (`StoppedAfterReading`, `Tested`, or `Crashed`), `attempts`, `steps`, `tokens`, `feature_map`, and `bug_finder_commit`; or `NoAnswer` if `bug-finder` did not emit a valid line |
| `files` | `list[FileRef]` | Plain evidence files found in `var/runs/<run_id>/attempt_N/artifacts/` (`trace.zip`, `failure.png`, `page_evidence.json`) with relative `path`, byte `size`, and `sha256` |

Key guarantees enforced by [save.py](../src/records/save.py) and tested in [test_records_local.py](../tests/test_records_local.py):

- **Atomic and immutable:** `save_record()` writes `<run_id>.part`, `fsync`s the file and directory, and renames atomically via `os.replace`. An existing `<run_id>.json` is never overwritten.
- **Redacted and storable:** `hide_secrets()` strips live keys and `storable()` replaces NUL bytes and lone surrogates with U+FFFD before emission and again before saving.
- **Safe artifact hashing:** `list_files()` opens directories and files with `O_NOFOLLOW` and `O_NONBLOCK`, skipping symlinks, pipes, and unreadable files instead of following or hanging on them.
- **Crashes still leave a record:** If `bug-finder` crashes or produces unreadable output, `recorder` still writes `<run_id>.json` with `Crashed` or `NoAnswer` (exiting `3`, `EXIT_NO_ANSWER`).

## Customer and site identity

Before `./bf run` starts `bug-finder` or spends any AI credits, [bf](../bf) checks three things on the host:

| Check | Source | Rule |
| --- | --- | --- |
| Customer name | `$BF_CUSTOMER_DIR/customer` (defaults to `~/.config/bug-finder-customer/customer`) | File must exist, be readable by UID 1000, and contain one lowercase slug (`a-z`, `0-9`, `-`, `_`, 1 to 63 chars, starting with a letter or digit) |
| Started site | `var/current-site.json` | Written atomically by `./bf start <website-branch>` only after `runner` and `website` are healthy (and deleted at the start of `./bf start` so a failed start leaves no stale site). Holds `application`, `app_commit`, and `site_tag` |
| Writable records folder | `BF_RECORDS_DIR` (`$BF_DATA_DIR/records`) | `./bf run` probes write access with a temporary file and removes it before calling Docker, stopping early if records cannot be saved |

## What is not in this repository

`bug-finder-orchestrator` is a public repository and keeps all database code and credentials out of its images and source tree:

- No database driver or ORM (`psycopg` is not in [pyproject.toml](../pyproject.toml)).
- No Neon connection strings, database passwords, or SQL migrations.
- No database network access or credentials in `bug-finder`, `recorder`, `runner`, `website`, or `sandbox` (pinned by [test_protections.py](../tests/test_protections.py)).

## How `wheresdiasd/bug-finder-database` consumes records

Database ingestion runs from the separate private repository `wheresdiasd/bug-finder-database`, isolated from the orchestrator's keys and containers:

| Responsibility | `bug-finder-orchestrator` (this public repo) | `wheresdiasd/bug-finder-database` (separate private repo) |
| --- | --- | --- |
| Google Secret Manager identity | `bug-finder` certificate (`$BF_IDENTITY_DIR`) | Separate `bug-finder-database` certificate identity |
| Secrets accessible | AI provider API keys and LangSmith key only | Neon PostgreSQL credentials only |
| Access to `var/records/` | `recorder` writes `RunRecord` v1 files (`network_mode: none`, no keys) | Reads `RunRecord` v1 files (and referenced `var/runs/` evidence) |
| Database code and migrations | None | Owns `psycopg`, schema migrations, and Neon writes |

Because `var/records/<run_id>.json` (`record_version: 1`) is the cross-repository contract, follow [change-a-contract.md](change-a-contract.md) before changing `RunRecord` or `FinishedRun`.
