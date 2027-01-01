# Saved run records and database boundary

<!-- Not in our code: PostgreSQL -->

Every `./bf run` saves one `RunRecord` v1 JSON file in `var/records/<run_id>.json`. Database persistence stays outside this repository in the separate private repository `wheresdiasd/bug-finder-database` (whose `main` branch holds the schema, append-only migrations, `setup-database`, and one-shot `./bf-db send` sender).

| Path or repo | Written by | Holds | Handoff role |
| --- | --- | --- | --- |
| `$BF_CUSTOMER_DIR/customer` | Operator (default `~/.config/bug-finder-customer/customer`) | One lowercase slug (`^[a-z0-9][a-z0-9_-]{0,62}$`) | Copied into `place.customer` |
| `var/current-site.json` | `./bf start <website-branch>` | `application`, `app_commit`, `site_tag` | `application` and `app_commit` copied into `place` |
| `var/records/<run_id>.json` | `recorder` ([save.py](../src/records/save.py)) | One `RunRecord` (`record_version: 1`) | Read-only input contract for `wheresdiasd/bug-finder-database` |
| `var/runs/<run_id>/` | `runner` and `sandbox` | Attempt scripts and evidence files | Referenced by path, size, and SHA-256 in `RunRecord.files` (not mounted by the database sender) |
| `wheresdiasd/bug-finder-database` | Separate private repo (`main`) | Neon PostgreSQL schema, append-only migrations, `setup-database`, and one-shot `./bf-db send` | Reads `var/records/<run_id>.json` read-only (no `var/runs/` mount) with its own `bug-finder-database` Google Secret Manager identity |

## What `var/records/<run_id>.json` holds

One JSON line matching `RunRecord` in [record.py](../src/records/record.py) (diagrams in [What a run saves](contracts.md#what-a-run-saves)):

| Field | Type | Meaning |
| --- | --- | --- |
| `record_version` | `1` | Public handoff schema version |
| `run_id` | 12 lowercase hex chars | Chosen by `./bf run`; matches `<run_id>.json` and `var/runs/<run_id>/` |
| `place` | `Place` | `customer`, `application`, and `app_commit` |
| `report` | Text | Bug report text given to `./bf run`, with secrets hidden and unstorable text replaced |
| `started_at` | `UtcTime` | ISO 8601 UTC timestamp recorded by `./bf run` |
| `finished` | `FinishedRun` or `NoAnswer` | Ending (`StoppedAfterReading`, `Tested`, or `Crashed`), `attempts`, `steps`, `tokens`, `feature_map`, and `bug_finder_commit`; or `NoAnswer` on invalid stdout |
| `files` | `list[FileRef]` | Plain evidence files in `var/runs/<run_id>/attempt_N/artifacts/` (`trace.zip`, `failure.png`, `page_evidence.json`) with relative `path`, byte `size`, and `sha256` |

Guarantees enforced by [save.py](../src/records/save.py) and tested in [test_records_local.py](../tests/test_records_local.py):

- **Atomic writes, no sequential overwrite:** `save_record()` writes `<run_id>.part`, `fsync`s file and folder, and renames atomically via `os.replace`. Sequential saves refuse to overwrite an existing `<run_id>.json`.
- **Redacted and storable:** `hide_secrets()` strips live keys and `storable()` replaces NUL bytes and lone surrogates with U+FFFD before emission and before saving.
- **Safe hashing:** `list_files()` opens folders with `O_DIRECTORY` and `O_NOFOLLOW`, and evidence files with `O_NOFOLLOW` and `O_NONBLOCK`, skipping symlinks, pipes, and unreadable files.
- **Crashes still save a record:** Unreadable output or a crash writes `NoAnswer` or `Crashed` and exits `3` (`EXIT_NO_ANSWER`).

## Host preflight checks

Before `./bf run` starts `bug-finder` or spends AI credits, [bf](../bf) checks four things:

| Check | Source | Rule |
| --- | --- | --- |
| Started site | `var/current-site.json` | Written atomically by `./bf start` after `runner` and `website` are healthy (removed at the start of `./bf start`). Must hold valid `application` and `app_commit` |
| Customer name | `$BF_CUSTOMER_DIR/customer` | Exists, readable by UID 1000, one lowercase slug (`a-z`, `0-9`, `-`, `_`, 1 to 63 chars, starting with a letter or digit) |
| Writable records folder | `BF_RECORDS_DIR` (`$BF_DATA_DIR/records`) | Temp-file probe must succeed before calling Docker |
| Google certificate | `$BF_IDENTITY_DIR` | All four files (`credential-config.json`, `certificate-config.json`, `certificate.pem`, `private-key.pem`) readable by UID 1000; warns if expiring within 30 days |

## What is not in this repository

- No database driver or ORM (`psycopg` is not in [pyproject.toml](../pyproject.toml)).
- No Neon connection strings, database passwords, or SQL migrations.
- `bug-finder` has outbound internet for AI APIs and LangSmith, but holds no database driver and no database credentials.
- `recorder`, `runner`, `website`, and `sandbox` use `network_mode: none` (pinned by [test_protections.py](../tests/test_protections.py), which pins keys, network modes, mounts, and limits).

## Boundary with `wheresdiasd/bug-finder-database`

`wheresdiasd/bug-finder-database` is the separate private repository for Neon PostgreSQL persistence. Its `main` branch holds the schema, append-only migrations, `setup-database`, and one-shot `./bf-db send` sender. The `bug-finder-database` Google identity is merged in `wheresdiasd/oneup-platform` PR #1 (pending secret entry in Cloud Shell).

| Responsibility | `bug-finder-orchestrator` (this public repo) | `wheresdiasd/bug-finder-database` (separate private repo) |
| --- | --- | --- |
| Secret Manager identity | `bug-finder` certificate (`$BF_IDENTITY_DIR`) | Separate `bug-finder-database` certificate identity (pending secret entry in Cloud Shell) |
| Secrets | AI provider keys and LangSmith key only | Neon PostgreSQL credentials only |
| `var/records/` access | `recorder` writes `RunRecord` v1 files (`network_mode: none`, no keys) | One-shot `./bf-db send` reads `var/records/<run_id>.json` read-only (no `var/runs/` mount) |
| Database code | None | Schema, append-only migrations, `setup-database`, `psycopg`, and Neon writes |

Before changing `RunRecord` or `FinishedRun`, follow [change-a-contract.md](change-a-contract.md).
