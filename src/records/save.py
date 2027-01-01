"""The recorder: read the bug finder's one FinishedRun line on stdin, and save the record of the run.

    python -m src.records.save --run-id <id> --customer <name> ... < finished-run.json

It runs in its own container, with no keys, no network and no Docker. It can read the run folders
and write only the records folder. It trusts nothing it reads: a line it can't use is saved as a
`NoAnswer`, and an evidence file that is a link or not a plain file is left out.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import stat
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import BinaryIO

from pydantic import ValidationError

from src.orchestrator.event_logger import safe_error_text, write_stderr
from src.orchestrator.finished_run import (
    Crashed, FinishedRun, Stage1Output, Stage2Output, StoppedAfterReading, Tested, format_cli_output, storable,
    unstorable_text,
)
from src.orchestrator.redaction import hide_secrets
from src.records.record import ARTIFACT_NAMES, FileRef, NoAnswer, Place, RunRecord
from src.sandbox.runner_service import MAX_ATTEMPT, RUN_ID_RE

# One line bigger than this is not read. The largest seen so far was about 64 KiB.
MAX_RECORD_BYTES = 4 * 1024 * 1024
CHUNK_BYTES = 64 * 1024
# How ./bf learns what happened. Python exits 1 on an uncaught error, so no exit here uses 1.
EXIT_ANSWERED = 0
EXIT_NOT_SAVED = 2
EXIT_NO_ANSWER = 3
# A link is never followed, and a pipe or device is never read, so a file can't point outside or hang the recorder.
_DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
_FILE_FLAGS = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK


def _run_id(text: str) -> str:
    if not RUN_ID_RE.fullmatch(text):
        raise argparse.ArgumentTypeError("a run ID is 12 lowercase hex characters")
    return text


def build_parser() -> argparse.ArgumentParser:
    """Create the argument parser. ./bf fills in every value."""
    parser = argparse.ArgumentParser(description="Save the record of one run from the FinishedRun line on stdin.")
    parser.add_argument("--run-id", type=_run_id, required=True)
    parser.add_argument("--customer", required=True)
    parser.add_argument("--application", required=True)
    parser.add_argument("--app-commit", required=True)
    parser.add_argument("--report", required=True, help="The bug report text.")
    parser.add_argument("--started-at", required=True, help="When the run started, in ISO 8601 with a UTC offset.")
    parser.add_argument("--exit-code", type=int, default=None, help="The bug finder's exit code.")
    parser.add_argument("--runs-dir", required=True, type=Path)
    parser.add_argument("--records-dir", required=True, type=Path)
    return parser


def _refuse_constant(name: str) -> object:
    raise ValueError(f"{name} is not JSON")


def _refuse_duplicates(pairs: list[tuple[str, object]]) -> dict[str, object]:
    found = dict(pairs)
    if len(found) != len(pairs):
        raise ValueError("a key appears twice")
    return found


def read_finished_run(stream: BinaryIO, run_id: str, exit_code: int | None = None) -> FinishedRun | NoAnswer:
    """Read exactly one JSON line of one FinishedRun for this run, or say why there is no answer."""
    data = stream.read(MAX_RECORD_BYTES + 1)
    if not data:
        return NoAnswer(reason="empty_output", exit_code=exit_code)
    if len(data) > MAX_RECORD_BYTES:
        return NoAnswer(reason="output_too_large", exit_code=exit_code)
    if not data.endswith(b"\n") or data.count(b"\n") != 1:
        return NoAnswer(reason="not_one_line", exit_code=exit_code)
    try:
        text = data[:-1].decode("utf-8")
    except UnicodeDecodeError:
        return NoAnswer(reason="not_utf8", exit_code=exit_code)
    try:
        parsed: object = json.loads(text, parse_constant=_refuse_constant, object_pairs_hook=_refuse_duplicates)
    # Deep nesting such as 200,000 `[` raises RecursionError, which is not a ValueError.
    except (ValueError, RecursionError):
        return NoAnswer(reason="not_json", exit_code=exit_code)
    if not isinstance(parsed, dict):
        return NoAnswer(reason="not_an_object", exit_code=exit_code)
    # The bug finder replaces these before it writes, so finding one means that something else wrote the line.
    if unstorable_text(parsed):
        return NoAnswer(reason="unstorable_text", exit_code=exit_code)
    try:
        finished = FinishedRun.model_validate_json(text)
    except ValidationError:
        return NoAnswer(reason="wrong_shape", exit_code=exit_code)
    if finished.run_id != run_id:
        return NoAnswer(reason="wrong_run_id", exit_code=exit_code)
    return finished


@contextmanager
def _opened(name: str | Path, flags: int, inside: int | None = None, *, top: bool = False) -> Iterator[int | None]:
    """Yield an open descriptor, or None when it can't be opened, such as for a link.

    `name` is opened inside the open folder `inside`. Only the `top` folder is opened by its path.
    """
    if inside is None and not top:
        yield None
        return
    try:
        fd = os.open(name, flags, dir_fd=inside)
    except OSError:
        yield None
        return
    try:
        yield fd
    finally:
        os.close(fd)


def _measure(fd: int) -> tuple[int, str] | None:
    """Return the size and SHA-256 of a plain file, or None for anything else or a file that can't be read."""
    digest, size = hashlib.sha256(), 0
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            return None
        while chunk := os.read(fd, CHUNK_BYTES):
            digest.update(chunk)
            size += len(chunk)
    except OSError:
        return None
    return size, digest.hexdigest()


def list_files(runs_dir: Path, run_id: str) -> list[FileRef]:
    """Return the evidence files of every attempt, as plain files only."""
    found: list[FileRef] = []
    with _opened(runs_dir, _DIR_FLAGS, top=True) as runs, _opened(run_id, _DIR_FLAGS, runs) as run:
        if run is None:
            return found
        for attempt in range(1, MAX_ATTEMPT + 1):
            with _opened(f"attempt_{attempt}", _DIR_FLAGS, run) as folder, _opened("artifacts", _DIR_FLAGS, folder) as artifacts:
                if artifacts is None:
                    continue
                for name in ARTIFACT_NAMES:
                    with _opened(name, _FILE_FLAGS, artifacts) as fd:
                        measured = None if fd is None else _measure(fd)
                    if measured is not None:
                        size, sha256 = measured
                        path = f"{run_id}/attempt_{attempt}/artifacts/{name}"
                        found.append(FileRef(attempt=attempt, name=name, path=path, size=size, sha256=sha256))
    return found


def save_record(record: RunRecord, records_dir: Path) -> bool:
    """Write `<run_id>.json` whole, or not at all. Return False, and change nothing, when it already exists."""
    final = records_dir / f"{record.run_id}.json"
    if os.path.lexists(final):
        return False
    data = storable(hide_secrets(record.model_dump(mode="json")))
    body = json.dumps(data, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf-8") + b"\n"
    part = records_dir / f"{record.run_id}.part"
    with open(os.open(part, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o640), "wb") as handle:
        handle.write(body)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(part, final)
    with _opened(records_dir, _DIR_FLAGS, top=True) as folder:
        if folder is not None:
            os.fsync(folder)
    return True


def _answer_text(finished: FinishedRun) -> str | None:
    """Return the JSON that the bug finder printed before records existed, or None for a crash."""
    match finished.ending:
        case StoppedAfterReading(reading=reading):
            return format_cli_output(Stage1Output(stage1=reading))
        case Tested(reading=reading, result=result):
            return format_cli_output(Stage2Output(run_id=finished.run_id, stage1=reading, stage2=result))
        case Crashed(stage=stage, error_type=error_type, error=error):
            where = stage.value if stage is not None else "the pipeline"
            write_stderr(f"The run stopped with an error in {where}: {error_type}: {error}\n")
            return None


def main(argv: list[str] | None = None, stdin: BinaryIO | None = None) -> int:
    """Save the record, then print the answer. Exit 0 with an answer, 3 saved without one, and 2 when nothing was saved."""
    args = build_parser().parse_args(argv)
    finished = read_finished_run(stdin or sys.stdin.buffer, args.run_id, args.exit_code)
    try:
        record = RunRecord(
            run_id=args.run_id,
            place=Place(customer=args.customer, application=args.application, app_commit=args.app_commit),
            report=args.report,
            started_at=args.started_at,
            finished=finished,
            files=list_files(args.runs_dir, args.run_id),
        )
    except ValidationError as exc:
        write_stderr(f"The recorder was given a value it can't save, so nothing was saved:\n{exc}\n")
        return EXIT_NOT_SAVED
    try:
        saved = save_record(record, args.records_dir)
    except OSError as exc:
        write_stderr(f"Could not save the run record in {args.records_dir}: {safe_error_text(exc)}\n")
        return EXIT_NOT_SAVED
    if not saved:
        write_stderr(f"A record of run {args.run_id} was already saved. It was left as it was.\n")
    if isinstance(finished, NoAnswer):
        write_stderr(f"The bug finder gave no answer that could be read: {finished.reason} (exit code {finished.exit_code}).\n")
        return EXIT_NO_ANSWER
    text = _answer_text(finished)
    if text is None:
        return EXIT_NO_ANSWER
    print(text.encode("utf-8", errors="replace").decode("utf-8"), flush=True)
    return EXIT_ANSWERED


if __name__ == "__main__":
    raise SystemExit(main())
