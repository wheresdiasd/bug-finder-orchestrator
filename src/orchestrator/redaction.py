"""Hide keys in values before they are written anywhere."""

import json
import os
import re
from typing import Any


HIDDEN = "[hidden]"
_SECRET_NAME = re.compile(r"(KEY|TOKEN|SECRET|PASSWORD)$")
_KEY_FORMATS = re.compile(
    r"\b(?:sk-|lsv2_|gh[pousr]_|github_pat_)[A-Za-z0-9_-]{16,}|\bAIza[A-Za-z0-9_-]{30,}|\bAKIA[A-Z0-9]{16}\b"
)


def _own_keys() -> list[str]:
    """This process's own keys, longest first so a key inside another key is not left half shown."""
    keys = {value for name, value in os.environ.items() if len(value) >= 12 and _SECRET_NAME.search(name)}
    return sorted(keys, key=len, reverse=True)


def hide_secrets_in_text(text: str) -> str:
    """Replace this process's own keys, and anything shaped like a common key."""
    for key in _own_keys():
        text = text.replace(key, HIDDEN)
    return _KEY_FORMATS.sub(HIDDEN, text)


def hide_secrets(value: Any) -> Any:
    """Return a copy of a JSON-ready value with keys hidden in every string, dict key and number."""
    if isinstance(value, str):
        return hide_secrets_in_text(value)
    if isinstance(value, dict):
        return {hide_secrets(name): hide_secrets(item) for name, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [hide_secrets(item) for item in value]
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        written = json.dumps(value)
        return value if hide_secrets_in_text(written) == written else HIDDEN
    return value
