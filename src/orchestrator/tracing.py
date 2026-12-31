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
from collections.abc import Callable, Iterator
from typing import Any, Literal, ParamSpec, TypeVar

import langsmith
from langsmith import client as ls_client
from langsmith import run_trees as ls_run_trees
from langsmith import traceable, tracing_context
from langsmith._internal import _operations as ls_operations
from langsmith._internal import _orjson as ls_orjson
from langsmith._internal import _serde as ls_serde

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
_ORIG_DUMPS_JSON: Any = None


def _unwrap_original(fn: Any) -> Any:
    while hasattr(fn, "_bf_orig"):
        fn = fn._bf_orig
    return fn


def _version_in_tested_range(version: str) -> bool:
    match = re.fullmatch(r"(\d+)\.(\d+)\.(\d+)", version.strip())
    return match is not None and _TESTED_LANGSMITH_RANGE[0] <= tuple(int(g) for g in match.groups()) <= _TESTED_LANGSMITH_RANGE[1]


def _has_image_media_type(mapping: dict[str, Any]) -> bool:
    return any(isinstance(mapping.get(k), str) and mapping[k].strip().lower().startswith("image/") for k in _IMAGE_MEDIA_KEYS)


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


def _redact_json(value: Any, keys: tuple[str, ...], *, force_image_data: bool = False) -> Any:
    """Redact plain JSON structures (dict, list, str, int, float) in one pass."""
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
        result: dict[str, Any] = {}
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


def redact_trace(value: Any) -> Any:
    """Serialize via LangSmith's JSON path (redacting bytes), then redact the plain JSON tree."""
    return _redact_json(ls_orjson.loads(_ORIG_DUMPS_JSON(value)), own_secret_keys())


def _wrap(orig: Any, fn: Any) -> Any:
    fn._bf_orig = orig
    return fn


def _make_simple_default(orig: Any) -> Any:
    def _wrapped(obj: Any) -> Any:
        if isinstance(obj, (bytes, bytearray, memoryview)):
            cleaned = _redact_bytes(bytes(obj))
            return cleaned if isinstance(cleaned, str) else orig(cleaned)
        return orig(obj)

    return _wrap(orig, _wrapped)


def _make_dumps_json(orig: Any) -> Any:
    # Fail closed: if redact_trace raises, never fall back to raw serialization.
    return _wrap(orig, lambda obj: ls_orjson.dumps(redact_trace(obj)))


def _make_request_with_retries(orig: Any) -> Any:
    def _redact_kw(mapping: dict[str, Any]) -> dict[str, Any]:
        return {k: (redact_trace(v) if k in ("json", "params") and v is not None else v) for k, v in mapping.items()}

    def _wrapped(self: Any, method: Any, pathname: str, *, request_kwargs: Any = None, **kwargs: Any) -> Any:
        if request_kwargs is not None:
            request_kwargs = _redact_kw(request_kwargs)
        return orig(self, method, pathname, request_kwargs=request_kwargs, **_redact_kw(kwargs))

    return _wrap(orig, _wrapped)


def install_langsmith_redaction() -> None:
    """Install the LangSmith upload chokepoint if the installed SDK matches the tested contract."""
    global _INSTALLED, _ORIG_DUMPS_JSON
    if _INSTALLED:
        return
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
        _ORIG_DUMPS_JSON = _unwrap_original(ls_serde.dumps_json)
        dumps_wrapper = _make_dumps_json(_ORIG_DUMPS_JSON)
        ls_serde.dumps_json = ls_operations._dumps_json = ls_client._dumps_json = ls_run_trees._dumps_json = dumps_wrapper
        ls_serde._simple_default = _make_simple_default(_unwrap_original(ls_serde._simple_default))
        ls_client.Client.request_with_retries = _make_request_with_retries(  # type: ignore[method-assign]
            _unwrap_original(ls_client.Client.request_with_retries)
        )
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
