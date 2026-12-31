"""Keys must never reach the event log, whatever characters they contain."""

from __future__ import annotations

import ast
import json
import os
import subprocess
import sys
from enum import Enum
from pathlib import Path
from typing import Any

import pytest

from src.orchestrator.event_logger import EventLogger
from src.orchestrator.redaction import hide_secrets

ROOT = Path(__file__).parent.parent


def _write(tmp_path: Path, payload: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    """Log one event and return the file's raw text and its parsed payload."""
    log = tmp_path / "events.jsonl"
    EventLogger(log).log("run", "stage", "event", payload)
    raw = log.read_text(encoding="utf-8")
    return raw, json.loads(raw)["payload"]


@pytest.mark.parametrize(
    "key",
    [
        'made-up"quote"key',
        "made-up\\backslash\\key",
        "made-up\nnewline\nkey",
        "made-up\ttab\tkey",
        "made-up-açcént-kéy",
    ],
    ids=["quote", "backslash", "newline", "tab", "accent"],
)
def test_keys_with_characters_json_escapes_are_hidden(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, key: str
) -> None:
    monkeypatch.setenv("MADE_UP_API_KEY", key)
    embedded_json = json.dumps({"token": key})
    raw, payload = _write(tmp_path, {"error": f"used {key} here", "embedded": embedded_json})
    assert payload == {"error": "used [hidden] here", "embedded": '{"token": "[hidden]"}'}
    assert key not in raw and json.dumps(key)[1:-1] not in raw
    assert raw.count("\n") == 1


def test_keys_are_hidden_in_nested_values_and_dict_keys(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    key = 'nested"made-up\\key'
    monkeypatch.setenv("MADE_UP_TOKEN", key)
    raw, payload = _write(tmp_path, {"list": [{"deep": (key, [f"a {key} b"])}], key: {f"x-{key}": 1}})
    assert payload == {"list": [{"deep": ["[hidden]", ["a [hidden] b"]]}], "[hidden]": {"x-[hidden]": 1}}
    assert "made-up" not in raw


def test_a_key_inside_another_key_leaves_nothing_behind(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("A_SHORT_SECRET", "made-up-short")
    monkeypatch.setenv("B_LONG_SECRET", "made-up-short-and-long-tail")
    raw, payload = _write(tmp_path, {"both": "made-up-short-and-long-tail then made-up-short"})
    assert payload == {"both": "[hidden] then [hidden]"}
    assert "long-tail" not in raw


@pytest.mark.parametrize(
    "key",
    [
        "sk-" + "a1b2" * 6,
        "lsv2_" + "a1b2" * 6,
        "ghp_" + "a1b2" * 6,
        "github_pat_" + "a1b2" * 6,
        "AIza" + "a1b2" * 8,
        "AKIA" + "A1B2" * 4,
    ],
)
def test_known_key_formats_are_hidden_without_being_set(tmp_path: Path, key: str) -> None:
    raw, payload = _write(tmp_path, {"error": f"sent {key}.", key: "as a name"})
    assert payload == {"error": "sent [hidden].", "[hidden]": "as a name"}
    assert key not in raw


def test_text_values_that_are_not_plain_str_are_hidden(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    class Holder(str, Enum):
        KEY = 'enum"made-up-key'

    monkeypatch.setenv("MADE_UP_PASSWORD", Holder.KEY.value)
    monkeypatch.setenv("MADE_UP_NUMBER_KEY", "123456789012")
    raw, payload = _write(tmp_path, {"enum": Holder.KEY, Holder.KEY: 1, "number": 123456789012, "other": 42})
    assert payload == {"enum": "[hidden]", "[hidden]": 1, "number": "[hidden]", "other": 42}
    assert "made-up" not in raw and "123456789012" not in raw


def test_ordinary_values_are_unchanged(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SHORT_KEY", "too-short")
    monkeypatch.setenv("NOT_A_KEY_NAME", "long-enough-but-not-secret")
    payload = {
        "text": 'says "too-short" and long-enough-but-not-secret, café\\path\nline',
        "items": [1, 2.5, True, None, {"sk-short": "risk-based task-list"}],
    }
    raw, written = _write(tmp_path, payload)
    assert written == payload
    assert hide_secrets(payload) == payload
    assert raw == json.dumps(json.loads(raw)) + "\n"


def test_log_returns_the_record_it_was_given(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MADE_UP_API_KEY", "made-up-returned-key")
    payload = {"error": "used made-up-returned-key"}
    record = EventLogger(tmp_path / "events.jsonl").log("run", "stage", "event", payload)
    assert record["payload"] == payload
    assert payload == {"error": "used made-up-returned-key"}


@pytest.mark.parametrize(
    ("raw_text", "expected"),
    [
        ("tag_AKIA" + "A1B2" * 4, "tag_[hidden]"),
        ("tag_AKIA" + "A1B2" * 4 + "_suffix", "tag_[hidden]_suffix"),
        ("prefix_sk-" + "a1b2" * 6, "prefix_[hidden]"),
        ("my_ghp_" + "a1b2" * 6, "my_[hidden]"),
        ("x_lsv2_" + "a1b2" * 6, "x_[hidden]"),
        ("x_github_pat_" + "a1b2" * 6, "x_[hidden]"),
        ("x_AIza" + "a1b2" * 8, "x_[hidden]"),
    ],
)
def test_known_key_formats_after_underscore_are_hidden(raw_text: str, expected: str) -> None:
    assert hide_secrets(raw_text) == expected


@pytest.mark.parametrize(
    "identifier",
    [
        "risk-based-authentication-flow",
        "task-list-item-component-1234567890",
        "desk-chair-123456789012345678",
        "myAKIA1234567890ABCDEF",
        "AKIA1234567890ABCDEFGH",
        "AKIA_CONFIG_OPTION_NAME",
        "my_task_sk_not_a_key_1234567890",
        "highp_1234567890abcdef1234",
        "myAIza" + "a1b2" * 8,
    ],
)
def test_ordinary_identifiers_are_not_hidden(identifier: str) -> None:
    assert hide_secrets(identifier) == identifier


def test_a_crash_after_the_keys_load_prints_no_key() -> None:
    """A stage that fails before the first opinion ends the command with a traceback, which ./bf also saves to a log."""
    code = (
        "import os\n"
        "from src.orchestrator.keys import load_keys\n"
        "load_keys()\n"
        "raise RuntimeError('Incorrect API key provided: ' + os.environ['SOME_API_KEY'])\n"
    )
    env = {name: os.environ[name] for name in ("PATH", "HOME") if name in os.environ}
    env |= {"BF_KEY_SOURCE": "env", "SOME_API_KEY": "made-up-crash-secret"}
    done = subprocess.run([sys.executable, "-c", code], cwd=ROOT, env=env, capture_output=True, text=True, timeout=60)
    assert done.returncode == 1
    assert "Traceback (most recent call last):" in done.stderr
    assert "RuntimeError: Incorrect API key provided: [hidden]" in done.stderr
    assert "made-up-crash-secret" not in done.stdout + done.stderr


def _own_ways_out(source: str) -> list[int]:
    """Lines that reach the terminal's error output, or log a failed stage, without the shared function."""
    lines: list[int] = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Attribute) and node.attr in ("stderr", "__stderr__", "print_exc", "print_exception", "format_exc", "format_exception"):
            lines.append(node.lineno)
        elif isinstance(node, ast.ImportFrom) and node.module == "sys" and any(a.name == "stderr" for a in node.names):
            lines.append(node.lineno)
    return lines


def test_only_the_event_logger_prints_and_formats_errors() -> None:
    """Keys got out three times through a new place that wrote text. One module now writes errors, and it hides keys."""
    for folder in ("src/orchestrator", "prompt_checks"):
        for path in sorted((ROOT / folder).rglob("*.py")):
            if path.name == "event_logger.py":
                continue
            lines = _own_ways_out(path.read_text(encoding="utf-8"))
            assert not lines, (
                f"{path}: lines {lines} write or format an error. "
                "Use write_stderr, traceback_text or failure_logged from src/orchestrator/event_logger.py"
            )


@pytest.mark.parametrize(
    "source",
    [
        "import sys\nprint('x', file=sys.stderr)",
        "import sys\nsys.stderr.write('x')",
        "from sys import stderr",
        "import traceback\ntraceback.print_exc()",
        "import traceback\nx = ''.join(traceback.format_exception(exc))",
    ],
)
def test_the_error_output_check_catches_every_form(source: str) -> None:
    assert _own_ways_out(source)
    assert not _own_ways_out("write_stderr(traceback_text(exc))\nprint('answer')")
