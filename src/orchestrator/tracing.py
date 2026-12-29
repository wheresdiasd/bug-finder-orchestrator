"""Single-chokepoint redaction for all LangSmith uploads, active on package import."""

from __future__ import annotations

import collections
import contextlib
import dataclasses
import datetime
import decimal
import ipaddress
import json
import os
import re
import threading
import uuid
from collections.abc import Iterator, Mapping
from typing import Any
from zoneinfo import ZoneInfo

from langsmith import client as ls_client
from langsmith import run_trees as ls_run_trees
from langsmith import tracing_context
from langsmith._internal import _operations as ls_operations
from langsmith._internal import _serde as ls_serde
from pydantic import BaseModel

from src.orchestrator.redaction import (
    HIDDEN,
    KEY_FORMATS_BYTES,
    hide_secrets_in_text_with_keys,
    own_secret_keys,
)

IMAGE_HIDDEN = "[image hidden]"
_IMAGE_HIDDEN_BYTES = IMAGE_HIDDEN.encode("ascii")
_HIDDEN_BYTES = HIDDEN.encode("ascii")

_DATA_IMAGE_URI_PATTERN = (
    r"data:image/[A-Za-z0-9.+-]+(?:;[A-Za-z0-9=+._-]+)*;base64,"
    r"[A-Za-z0-9+/=_-]+(?:[ \t]*\r?\n[ \t]*[A-Za-z0-9+/=_-]+)*"
)
_DATA_IMAGE_URI = re.compile(_DATA_IMAGE_URI_PATTERN, re.IGNORECASE)
_DATA_IMAGE_URI_BYTES = re.compile(_DATA_IMAGE_URI_PATTERN.encode("ascii"), re.IGNORECASE)

_SAFE_PASSTHROUGH_TYPES = (
    datetime.datetime,
    datetime.date,
    datetime.time,
    datetime.timedelta,
    datetime.timezone,
    ZoneInfo,
    uuid.UUID,
    decimal.Decimal,
    ipaddress.IPv4Address,
    ipaddress.IPv4Interface,
    ipaddress.IPv4Network,
    ipaddress.IPv6Address,
    ipaddress.IPv6Interface,
    ipaddress.IPv6Network,
)
_IMAGE_MEDIA_KEYS = ("mime_type", "media_type", "content_type")
_IMAGE_DATA_KEYS = ("base64", "data")

_INSTALL_LOCK = threading.Lock()
_INSTALLED = False
_ORIG_DUMPS_JSON = ls_serde.dumps_json
_ORIG_REQUEST_WITH_RETRIES = ls_client.Client.request_with_retries


def _is_data_image_str(value: Any) -> bool:
    return isinstance(value, str) and value.lstrip().lower().startswith("data:image/")


def _is_raw_image_bytes(raw: bytes) -> bool:
    return (
        raw.startswith(b"\x89PNG\r\n\x1a\n")
        or raw.startswith(b"\xff\xd8\xff")
        or raw.startswith((b"GIF87a", b"GIF89a"))
        or (len(raw) >= 12 and raw[:4] == b"RIFF" and raw[8:12] == b"WEBP")
    )


def _has_image_media_type(mapping: Mapping[Any, Any]) -> bool:
    return any(
        isinstance(mapping.get(key), str) and mapping[key].strip().lower().startswith("image/")
        for key in _IMAGE_MEDIA_KEYS
    )


def _is_image_dict(mapping: Mapping[Any, Any]) -> bool:
    block_type = mapping.get("type")
    if isinstance(block_type, str) and block_type.lower() in ("image", "image_url", "media"):
        return True
    return _has_image_media_type(mapping)


def _redact_str(text: str, keys: tuple[str, ...]) -> str:
    if text.lstrip().lower().startswith("data:image/"):
        return IMAGE_HIDDEN
    if "data:image/" in text.lower():
        text = _DATA_IMAGE_URI.sub(IMAGE_HIDDEN, text)
    return hide_secrets_in_text_with_keys(text, keys)


def _redact_bytes(raw: bytes, keys_bytes: tuple[bytes, ...]) -> bytes | str:
    if _is_raw_image_bytes(raw) or raw.lstrip().lower().startswith(b"data:image/"):
        return IMAGE_HIDDEN
    if b"data:image/" in raw.lower():
        raw = _DATA_IMAGE_URI_BYTES.sub(_IMAGE_HIDDEN_BYTES, raw)
    for key_bytes in keys_bytes:
        if key_bytes in raw:
            raw = raw.replace(key_bytes, _HIDDEN_BYTES)
    return KEY_FORMATS_BYTES.sub(_HIDDEN_BYTES, raw)


def _redact_mapping(
    mapping: Mapping[Any, Any],
    keys: tuple[str, ...],
    keys_bytes: tuple[bytes, ...],
    seen: set[int],
    *,
    force_image_data: bool = False,
) -> dict[Any, Any]:
    is_image = force_image_data or _is_image_dict(mapping)
    result: dict[Any, Any] = {}
    for k, v in mapping.items():
        redacted_k = _redact_value(k, keys, keys_bytes, seen)
        if is_image and k in _IMAGE_DATA_KEYS and isinstance(v, (str, bytes, bytearray, memoryview)):
            result[redacted_k] = IMAGE_HIDDEN
            continue
        if k in ("url", "image_url") and _is_data_image_str(v):
            result[redacted_k] = IMAGE_HIDDEN
            continue
        if k == "image_url" and isinstance(v, Mapping):
            result[redacted_k] = _redact_mapping(v, keys, keys_bytes, seen, force_image_data=True)
            continue
        if k in ("source", "inline_data") and isinstance(v, Mapping):
            child_is_image = is_image or _has_image_media_type(v)
            if child_is_image:
                result[redacted_k] = _redact_mapping(v, keys, keys_bytes, seen, force_image_data=True)
                continue
        result[redacted_k] = _redact_value(v, keys, keys_bytes, seen)
    return result


def _redact_value(
    value: Any,
    keys: tuple[str, ...],
    keys_bytes: tuple[bytes, ...],
    seen: set[int],
) -> Any:
    if value is None or isinstance(value, bool):
        return value
    if isinstance(value, str):
        return _redact_str(value, keys)
    if isinstance(value, (int, float)):
        if not keys:
            return value
        if isinstance(value, int) and -10**10 < value < 10**11:
            return value
        written = json.dumps(value)
        return value if hide_secrets_in_text_with_keys(written, keys) == written else HIDDEN
    if isinstance(value, (bytes, bytearray, memoryview)):
        return _redact_bytes(bytes(value), keys_bytes)
    if isinstance(value, os.PathLike):
        fspath = os.fspath(value)
        return _redact_str(fspath, keys) if isinstance(fspath, str) else _redact_bytes(fspath, keys_bytes)
    if isinstance(value, _SAFE_PASSTHROUGH_TYPES):
        return value
    if isinstance(value, BaseException):
        return {"error": type(value).__name__, "message": _redact_str(str(value), keys)}
    if isinstance(value, re.Pattern):
        return _redact_str(value.pattern, keys)
    if isinstance(value, type):
        return _redact_str(str(value), keys)

    obj_id = id(value)
    if obj_id in seen:
        return "[cycle]"
    seen.add(obj_id)
    try:
        if isinstance(value, Mapping):
            return _redact_mapping(value, keys, keys_bytes, seen)
        if isinstance(value, tuple):
            asdict = getattr(value, "_asdict", None)
            if callable(asdict):
                return _redact_mapping(asdict(), keys, keys_bytes, seen)
            return [_redact_value(item, keys, keys_bytes, seen) for item in value]
        if isinstance(value, (list, set, frozenset, collections.deque)):
            return [_redact_value(item, keys, keys_bytes, seen) for item in value]
        if isinstance(value, BaseModel):
            try:
                dumped: Any = value.model_dump(mode="python", exclude_none=True)
            except Exception:
                try:
                    dumped = value.model_dump(mode="json", exclude_none=True)
                except Exception:
                    dumped = str(value)
            return _redact_value(dumped, keys, keys_bytes, seen)
        if dataclasses.is_dataclass(value):
            return _redact_mapping(
                {f.name: getattr(value, f.name) for f in dataclasses.fields(value)},
                keys,
                keys_bytes,
                seen,
            )
        serialized = ls_serde._serialize_json(value)
        if serialized is value:
            return _redact_str(str(value), keys)
        return _redact_value(serialized, keys, keys_bytes, seen)
    finally:
        seen.discard(obj_id)


def redact_trace(value: Any) -> Any:
    """Strip inline image payloads and hide secrets in a single pass before LangSmith upload."""
    keys = own_secret_keys()
    keys_bytes = tuple(k.encode("utf-8") for k in keys)
    return _redact_value(value, keys, keys_bytes, set())


def _redacting_dumps_json(obj: Any) -> bytes:
    # Fail closed: if redact_trace raises, never fall back to serializing raw data.
    return _ORIG_DUMPS_JSON(redact_trace(obj))


def _redacting_request_with_retries(
    self: Any,
    method: Any,
    pathname: str,
    *,
    request_kwargs: Any = None,
    **kwargs: Any,
) -> Any:
    if request_kwargs is not None and "json" in request_kwargs and request_kwargs["json"] is not None:
        request_kwargs = {**request_kwargs, "json": redact_trace(request_kwargs["json"])}
    if "json" in kwargs and kwargs["json"] is not None:
        kwargs = {**kwargs, "json": redact_trace(kwargs["json"])}
    return _ORIG_REQUEST_WITH_RETRIES(self, method, pathname, request_kwargs=request_kwargs, **kwargs)


def install_langsmith_redaction() -> None:
    """Install the single LangSmith upload chokepoint without reading keys or creating a Client."""
    global _INSTALLED
    if _INSTALLED:
        return
    with _INSTALL_LOCK:
        if _INSTALLED:
            return
        ls_serde.dumps_json = _redacting_dumps_json
        ls_operations._dumps_json = _redacting_dumps_json
        ls_client._dumps_json = _redacting_dumps_json
        ls_run_trees._dumps_json = _redacting_dumps_json
        ls_client.Client.request_with_retries = _redacting_request_with_retries  # type: ignore[method-assign,assignment]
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
