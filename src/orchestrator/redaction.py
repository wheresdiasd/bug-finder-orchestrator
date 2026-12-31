"""Hide keys in values before they are written anywhere."""

import json
import os
import re


HIDDEN = "[hidden]"
_SECRET_SUFFIXES = ("KEY", "TOKEN", "SECRET", "PASSWORD")
_SECRET_SUFFIXES_B = tuple(s.encode("ascii") for s in _SECRET_SUFFIXES)
_KEY_FORMATS = re.compile(
    r"(?<![A-Za-z0-9])(?:(?:sk-|lsv2_|gh[pousr]_|github_pat_)[A-Za-z0-9_-]{16,}"
    r"|AIza[A-Za-z0-9_-]{30,}"
    r"|AKIA[A-Z0-9]{16}(?![A-Za-z0-9]))"
)
KEY_FORMATS_BYTES = re.compile(_KEY_FORMATS.pattern.encode("ascii"))


def own_secret_keys() -> tuple[str, ...]:
    """This process's own keys (raw and JSON-escaped), longest first."""
    if os.supports_bytes_environ:
        raw = [os.fsdecode(v) for k, v in os.environb.items() if k.endswith(_SECRET_SUFFIXES_B) and len(v) >= 12]
    else:
        raw = [v for n in os.environ if n.endswith(_SECRET_SUFFIXES) and len(v := os.environ[n]) >= 12]
    keys = {f for v in raw for f in (v, json.dumps(v)[1:-1], json.dumps(v, ensure_ascii=False)[1:-1])}
    return tuple(sorted(keys, key=len, reverse=True))


def hide_secrets_in_text_with_keys(text: str, keys: tuple[str, ...]) -> str:
    """Replace the supplied keys and anything shaped like a common key in text."""
    for key in keys:
        if key in text:
            text = text.replace(key, HIDDEN)
    return _KEY_FORMATS.sub(HIDDEN, text)


def hide_secrets_in_text(text: str) -> str:
    """Replace this process's own keys, and anything shaped like a common key."""
    return hide_secrets_in_text_with_keys(text, own_secret_keys())


def _hide_value(value: object, keys: tuple[str, ...]) -> object:
    if isinstance(value, str):
        return hide_secrets_in_text_with_keys(value, keys)
    if isinstance(value, dict):
        return {_hide_value(name, keys): _hide_value(item, keys) for name, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_hide_value(item, keys) for item in value]
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if not keys:
            return value
        if isinstance(value, int) and -10**10 < value < 10**11:
            return value
        written = json.dumps(value)
        return value if hide_secrets_in_text_with_keys(written, keys) == written else HIDDEN
    return value


def hide_secrets(value: object) -> object:
    """Return a copy of a JSON-ready value with keys hidden in every string, dict key and number.

    The copy is not the type that came in: a number that spells a key comes back as text and a tuple
    as a list, so the result is an `object` that a reader must check. Text, lists, tuples, dicts and
    numbers are searched. Any other value, bytes included, is returned as it is, and `json.dumps`
    then refuses it. For text alone, use `hide_secrets_in_text`, which returns text.
    """
    return _hide_value(value, own_secret_keys())
