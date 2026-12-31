"""Single-chokepoint redaction for all LangSmith uploads, active on package import.

Limits not covered by this chokepoint:
- Run and example binary attachments (the app sends none)
- `Client.upload_csv` (`POST /datasets/upload` raw file uploads)
- `AsyncClient` direct `json=` calls (its `_dumps_json` paths are covered)
- `Client.sessions.create`
- `RunTree.to_headers` tags (baggage metadata is redacted; tags are not)
- OpenTelemetry (`tracing_mode="otel"`) and native Rust (`langsmith_pyo3`) export
- Functions or aliases bound before `src.orchestrator` or `prompt_checks` is imported
- Integers of 2**64 or more become floats in traces; values nested about 300 levels
  deep lose their outputs

Note on LangSmith eval mode: `sync_langsmith_dataset` uploads redacted examples, so
`evaluate()` in LangSmith mode feeds the model the stored, redacted copy of a case.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import threading
from collections.abc import Callable, Iterator, Mapping
from typing import Literal, ParamSpec, TypeVar

import langsmith
import requests
from langsmith import client as ls_client
from langsmith import run_trees as ls_run_trees
from langsmith import traceable, tracing_context
from langsmith._internal import _operations as ls_operations
from langsmith._internal import _orjson as ls_orjson
from langsmith._internal import _serde as ls_serde
from pydantic import JsonValue

from src.orchestrator.redaction import (
    HIDDEN,
    KEY_FORMATS_BYTES,
    hide_secrets_in_text_with_keys,
    own_secret_keys,
)

IMAGE_HIDDEN = "[image hidden]"
_IMAGE_HIDDEN_BYTES = IMAGE_HIDDEN.encode("ascii")
_HIDDEN_BYTES = HIDDEN.encode("ascii")
_DATA_IMAGE_URI_PAT = (
    r"data:image/[A-Za-z0-9.+-]+(?:;[A-Za-z0-9=+._-]+)*;base64,"
    r"[A-Za-z0-9+/=_-]+(?:[ \t]*\r?\n[ \t]*[A-Za-z0-9+/=_-]+)*"
)
_DATA_IMAGE_URI = re.compile(_DATA_IMAGE_URI_PAT, re.IGNORECASE)
_DATA_IMAGE_URI_BYTES = re.compile(_DATA_IMAGE_URI_PAT.encode("ascii"), re.IGNORECASE)
_TESTED_LANGSMITH_RANGE = ((0, 18, 0), (0, 18, 3))
_IMAGE_MEDIA_KEYS = ("mime_type", "media_type", "content_type")
_IMAGE_DATA_KEYS = ("base64", "data")

_P = ParamSpec("_P")
_R = TypeVar("_R")
_F = TypeVar("_F")


def traced(name: str, run_type: Literal["chain", "tool"]) -> Callable[[Callable[_P, _R]], Callable[_P, _R]]:
    """Record each call of a function as a LangSmith run, and keep the function's own signature.

    Every stage uses this and not `traceable` itself. LangSmith declares the function that
    `traceable` returns as `(*args: Any, **kwargs: Any)`, so a call with wrong arguments passes the
    checker. The one ignore below gives the function its own signature back. Nothing changes when it runs.
    """

    def _wrap(fn: Callable[_P, _R]) -> Callable[_P, _R]:
        return traceable(name=name, run_type=run_type)(fn)  # type: ignore[return-value]

    return _wrap


_INSTALL_LOCK = threading.Lock()
_INSTALLED = False
_ORIG_DUMPS_JSON: Callable[[object], bytes] | None = None
# A replacement holds the function it replaced under this name. A function's type has no such
# attribute, so it is set and read by name. `_wrap` is the only writer.
_ORIG_ATTR = "_bf_orig"


def _unwrap_original(fn: _F) -> _F:
    """Return LangSmith's own function from under our replacements. A reload installs them twice."""
    while hasattr(fn, _ORIG_ATTR):
        fn = getattr(fn, _ORIG_ATTR)
    return fn


def _version_in_tested_range(version: str) -> bool:
    match = re.fullmatch(r"(\d+)\.(\d+)\.(\d+)", version.strip())
    return match is not None and _TESTED_LANGSMITH_RANGE[0] <= tuple(int(g) for g in match.groups()) <= _TESTED_LANGSMITH_RANGE[1]


def _has_image_media_type(mapping: dict[str, JsonValue]) -> bool:
    return any(isinstance(v := mapping.get(k), str) and v.strip().lower().startswith("image/") for k in _IMAGE_MEDIA_KEYS)


def _redact_str(text: str, keys: tuple[str, ...]) -> str:
    lower = text.lower()
    if lower.lstrip().startswith("data:image/"):
        return IMAGE_HIDDEN
    if "data:image/" in lower:
        text = _DATA_IMAGE_URI.sub(IMAGE_HIDDEN, text)
    return hide_secrets_in_text_with_keys(text, keys)


def _redact_bytes(raw: bytes) -> bytes | str:
    if (
        raw.startswith((b"\x89PNG\r\n\x1a\n", b"\xff\xd8\xff", b"GIF87a", b"GIF89a"))
        or (len(raw) >= 12 and raw[:4] == b"RIFF" and raw[8:12] == b"WEBP")
        or raw.lstrip().lower().startswith(b"data:image/")
    ):
        return IMAGE_HIDDEN
    if b"data:image/" in raw.lower():
        raw = _DATA_IMAGE_URI_BYTES.sub(_IMAGE_HIDDEN_BYTES, raw)
    for key in own_secret_keys():
        key_bytes = key.encode("utf-8")
        if key_bytes in raw:
            raw = raw.replace(key_bytes, _HIDDEN_BYTES)
    return KEY_FORMATS_BYTES.sub(_HIDDEN_BYTES, raw)


def _redact_json(value: JsonValue, keys: tuple[str, ...], *, force_image_data: bool = False) -> JsonValue:
    """Redact plain JSON structures (dict, list, str, int, float) in one pass.

    It takes parsed JSON only. Any other value would pass through with its text unread, so
    `redact_trace` serializes first, and mypy refuses a value that has not been through that step.
    """
    if isinstance(value, str):
        return _redact_str(value, keys)
    if isinstance(value, list):
        return [_redact_json(item, keys) for item in value]
    if isinstance(value, dict):
        block_type = value.get("type")
        is_image = (
            force_image_data
            or (isinstance(block_type, str) and block_type.lower() in ("image", "image_url", "media"))
            or _has_image_media_type(value)
        )
        result: dict[str, JsonValue] = {}
        for k, v in value.items():
            rk = _redact_str(k, keys)
            if is_image and k in _IMAGE_DATA_KEYS and isinstance(v, str):
                result[rk] = IMAGE_HIDDEN
            elif k in ("url", "image_url") and isinstance(v, str) and v.lstrip().lower().startswith("data:image/"):
                result[rk] = IMAGE_HIDDEN
            elif k == "image_url" and isinstance(v, dict):
                result[rk] = _redact_json(v, keys, force_image_data=True)
            elif k in ("source", "inline_data") and isinstance(v, dict) and (is_image or _has_image_media_type(v)):
                result[rk] = _redact_json(v, keys, force_image_data=True)
            else:
                result[rk] = _redact_json(v, keys)
        return result
    if isinstance(value, (int, float)) and not isinstance(value, bool) and keys:
        if not (isinstance(value, int) and -10**10 < value < 10**11):
            written = json.dumps(value)
            if hide_secrets_in_text_with_keys(written, keys) != written:
                return HIDDEN
    return value


def redact_trace(value: object) -> JsonValue:
    """Serialize via LangSmith's JSON path (redacting bytes), then redact the plain JSON tree."""
    if _ORIG_DUMPS_JSON is None:
        raise RuntimeError("LangSmith trace redaction is not installed.")
    # The parser returns Any. What it returns is JSON, because it has just parsed it.
    parsed: JsonValue = ls_orjson.loads(_ORIG_DUMPS_JSON(value))
    return _redact_json(parsed, own_secret_keys())


def _wrap(orig: object, fn: _F) -> _F:
    """Mark `fn` as the replacement of `orig`, and return it with its own type.

    Each replacement is assigned to LangSmith's name in the function that defines it. There mypy
    compares its signature with LangSmith's, and refuses one that LangSmith's callers could not call.
    """
    setattr(fn, _ORIG_ATTR, orig)
    return fn


def _redacted_dumps_json(obj: object) -> bytes:
    # Fail closed: if redact_trace raises, never fall back to raw serialization.
    return ls_orjson.dumps(redact_trace(obj))


def _replace_dumps_json() -> None:
    global _ORIG_DUMPS_JSON
    _ORIG_DUMPS_JSON = _unwrap_original(ls_serde.dumps_json)
    replacement = _wrap(_ORIG_DUMPS_JSON, _redacted_dumps_json)
    ls_serde.dumps_json = ls_operations._dumps_json = ls_client._dumps_json = ls_run_trees._dumps_json = replacement


def _replace_simple_default() -> None:
    # LangSmith wrote this function without types, so what it takes and returns is not known.
    orig: Callable[[object], object] = _unwrap_original(ls_serde._simple_default)

    def _wrapped(obj: object) -> object:
        if isinstance(obj, (bytes, bytearray, memoryview)):
            cleaned = _redact_bytes(bytes(obj))
            return cleaned if isinstance(cleaned, str) else orig(cleaned)
        return orig(obj)

    ls_serde._simple_default = _wrap(orig, _wrapped)


def _replace_request_with_retries() -> None:
    # The replacement passes on keyword arguments that it never reads, and mypy can't match those with
    # LangSmith's parameters one by one. So the original is held as a function that takes anything.
    orig: Callable[..., requests.Response] = _unwrap_original(  # type: ignore[explicit-any]
        ls_client.Client.request_with_retries
    )

    def _redact_kw(mapping: Mapping[str, object]) -> dict[str, object]:
        return {k: (redact_trace(v) if k in ("json", "params") and v is not None else v) for k, v in mapping.items()}

    def _wrapped(
        self: ls_client.Client,
        /,
        method: Literal["GET", "POST", "PUT", "PATCH", "DELETE"],
        pathname: str,
        *,
        request_kwargs: Mapping[str, object] | None = None,
        **kwargs: object,
    ) -> requests.Response:
        if request_kwargs is not None:
            request_kwargs = _redact_kw(request_kwargs)
        return orig(self, method, pathname, request_kwargs=request_kwargs, **_redact_kw(kwargs))

    # mypy refuses every assignment to a method. The ignore names that code only, so a replacement
    # whose signature does not fit LangSmith's is still an error here. The `/` is LangSmith's too:
    # without it, a keyword argument named `self` would stop at the replacement.
    ls_client.Client.request_with_retries = _wrap(orig, _wrapped)  # type: ignore[method-assign]


def install_langsmith_redaction() -> None:
    """Install the LangSmith upload chokepoint if the installed SDK matches the tested contract."""
    global _INSTALLED
    with _INSTALL_LOCK:
        if _INSTALLED:
            return
        targets = (
            (ls_serde, "dumps_json"), (ls_serde, "_simple_default"),
            (ls_operations, "_dumps_json"), (ls_client, "_dumps_json"),
            (ls_run_trees, "_dumps_json"), (getattr(ls_client, "Client", None), "request_with_retries"),
        )
        version = str(getattr(langsmith, "__version__", "unknown"))
        missing = [
            f"{obj.__name__}.{attr}" if obj is not None else f"Client.{attr}"
            for obj, attr in targets
            if obj is None or not callable(getattr(obj, attr, None))
        ]
        if not _version_in_tested_range(version) or missing:
            detail = f"; missing {', '.join(missing)}" if missing else ""
            raise RuntimeError(
                f"LangSmith trace redaction requires langsmith>=0.18.0,<=0.18.3 "
                f"(installed: langsmith=={version}{detail}). Run `uv sync` to install a tested version."
            )
        _replace_dumps_json()
        _replace_simple_default()
        _replace_request_with_retries()
        _INSTALLED = True


@contextlib.contextmanager
def disable_tracing() -> Iterator[None]:
    """Disable LangSmith and legacy LangChain v1 tracing without permanently altering caller env."""
    saved = {name: os.environ.pop(name, None) for name in ("LANGCHAIN_TRACING", "LANGCHAIN_HANDLER")}
    try:
        with tracing_context(enabled=False, parent=False):
            yield
    finally:
        for name, value in saved.items():
            if value is not None:
                os.environ[name] = value


install_langsmith_redaction()
