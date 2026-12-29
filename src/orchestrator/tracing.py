"""Single-chokepoint redaction for all LangSmith uploads, active on package import.

Limits not covered by this chokepoint:
- `Client.upload_csv` (`POST /datasets/upload` raw file uploads)
- `AsyncClient` direct `json=` calls (its `_dumps_json` paths are covered)
- OpenTelemetry (`tracing_mode="otel"`) and native Rust (`langsmith_pyo3`) export
- Functions or aliases bound before `src.orchestrator` or `prompt_checks` is imported

Note on LangSmith eval mode: `sync_langsmith_dataset` uploads redacted examples, so
`evaluate()` in LangSmith mode feeds the model the stored, redacted copy of a case.
"""

from __future__ import annotations

import atexit
import collections
import contextlib
import dataclasses
import datetime
import decimal
import ipaddress
import json
import logging
import os
import re
import threading
import uuid
import warnings
from collections.abc import Iterator, Mapping
from typing import Any
from zoneinfo import ZoneInfo

import langsmith
import requests
from langsmith import client as ls_client
from langsmith import run_trees as ls_run_trees
from langsmith import schemas as ls_schemas
from langsmith import tracing_context
from langsmith import utils as ls_utils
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
_CANARY_TOKEN = "ghp_CanaryRedactionCheck0123456789abcd"
_CANARY_BYTES = _CANARY_TOKEN.encode("ascii")

_logger = logging.getLogger(__name__)
_INSTALL_LOCK = threading.Lock()
_INSTALLED = False
_REDACTION_VERIFIED = False
_VERIFYING = False


def _unwrap_original(fn: Any) -> Any:
    """Recover the original LangSmith function across module reloads."""
    while hasattr(fn, "_bf_orig"):
        fn = fn._bf_orig
    return fn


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


def _redact_key(
    key: Any,
    keys: tuple[str, ...],
    keys_bytes: tuple[bytes, ...],
    seen: set[int],
) -> Any:
    redacted = _redact_value(key, keys, keys_bytes, seen)
    if isinstance(redacted, (str, int, float, bool, type(None))):
        return redacted
    return str(redacted)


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
        redacted_k = _redact_key(k, keys, keys_bytes, seen)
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


def _make_dumps_json(orig_dumps_json: Any) -> Any:
    def _redacting_dumps_json(obj: Any) -> bytes:
        # Fail closed: if redact_trace raises, never fall back to serializing raw data.
        return orig_dumps_json(redact_trace(obj))

    _redacting_dumps_json._bf_orig = orig_dumps_json  # type: ignore[attr-defined]
    return _redacting_dumps_json


def _make_request_with_retries(orig_request_with_retries: Any) -> Any:
    def _redacting_request_with_retries(
        self: Any,
        method: Any,
        pathname: str,
        *,
        request_kwargs: Any = None,
        **kwargs: Any,
    ) -> Any:
        if not _REDACTION_VERIFIED and not _VERIFYING and str(method).upper() in ("POST", "PUT", "PATCH"):
            raise RuntimeError("LangSmith upload blocked because trace redaction self-check failed.")
        if request_kwargs is not None:
            updated_rk: dict[str, Any] | None = None
            for field in ("json", "params"):
                if request_kwargs.get(field) is not None:
                    if updated_rk is None:
                        updated_rk = dict(request_kwargs)
                    updated_rk[field] = redact_trace(request_kwargs[field])
            if updated_rk is not None:
                request_kwargs = updated_rk
        for field in ("json", "params"):
            if kwargs.get(field) is not None:
                kwargs = {**kwargs, field: redact_trace(kwargs[field])}
        return orig_request_with_retries(self, method, pathname, request_kwargs=request_kwargs, **kwargs)

    _redacting_request_with_retries._bf_orig = orig_request_with_retries  # type: ignore[attr-defined]
    return _redacting_request_with_retries


def _make_serialize_run_dict(orig_serialize_run_dict: Any) -> Any:
    def _dropping_serialize_run_dict(operation: Any, payload: dict[str, Any]) -> Any:
        if payload.get("attachments"):
            if not _VERIFYING:
                _logger.warning("Dropping LangSmith run attachments because binary attachments bypass trace redaction.")
            payload = {k: v for k, v in payload.items() if k != "attachments"}
        return orig_serialize_run_dict(operation, payload)

    _dropping_serialize_run_dict._bf_orig = orig_serialize_run_dict  # type: ignore[attr-defined]
    return _dropping_serialize_run_dict


def _make_prepare_multipart_data(orig_prepare_multipart_data: Any) -> Any:
    def _dropping_prepare_multipart_data(self: Any, examples: Any, *args: Any, **kwargs: Any) -> Any:
        cleaned = []
        dropped = False
        for ex in examples:
            if getattr(ex, "attachments", None):
                dropped = True
                ex = ex.model_copy(update={"attachments": None})
            cleaned.append(ex)
        if dropped and not _VERIFYING:
            _logger.warning("Dropping LangSmith example attachments because binary attachments bypass trace redaction.")
        return orig_prepare_multipart_data(self, cleaned, *args, **kwargs)

    _dropping_prepare_multipart_data._bf_orig = orig_prepare_multipart_data  # type: ignore[attr-defined]
    return _dropping_prepare_multipart_data


class _CanarySession(requests.Session):
    """In-memory session for zero-network startup verification of LangSmith redaction."""

    def __init__(self) -> None:
        super().__init__()
        self.sent: list[tuple[str, str, bytes]] = []

    def mount(self, prefix: str, adapter: Any) -> None:
        return None

    def send(self, request: requests.PreparedRequest, **kwargs: Any) -> requests.Response:
        body = request.body
        if isinstance(body, bytes):
            body_bytes = body
        elif isinstance(body, str):
            body_bytes = body.encode("utf-8")
        elif callable(read_fn := getattr(body, "read", None)):
            raw_read = read_fn()
            body_bytes = raw_read if isinstance(raw_read, bytes) else str(raw_read).encode("utf-8")
        else:
            body_bytes = b""
        self.sent.append((request.method or "", request.url or "", body_bytes))
        resp = requests.Response()
        resp.request = request
        resp.url = request.url or ""
        resp.status_code = 200
        resp._content = b"{}"
        return resp


def _verify_redaction_interception() -> str | None:
    """Drive a made-up canary through real LangSmith client paths in-memory; return failure reason or None."""
    global _VERIFYING
    session = _CanarySession()
    client: Any = None
    _VERIFYING = True
    try:
        client = ls_client.Client(
            api_url="http://canary.invalid",
            api_key="lsv2_pt_" + "0" * 32,
            auto_batch_tracing=False,
            disable_prompt_cache=True,
            tracing_sampling_rate=1.0,
            workspace_id="",
            session=session,
        )
        # 1. Non-batch run upload (ls_client._dumps_json + request_with_retries).
        client.create_run(name="canary", inputs={"x": _CANARY_TOKEN}, run_type="chain", project_name="canary")
        # 2. Direct request_with_retries json= and params=.
        client.request_with_retries(
            "POST", "/canary", json={"x": _CANARY_TOKEN}, params={"q": _CANARY_TOKEN}
        )
        if len(session.sent) < 2:
            return "in-memory canary transport did not receive expected requests"
        for method, url, body in session.sent:
            if _CANARY_TOKEN in url or _CANARY_BYTES in body:
                return f"canary leaked raw via {method} {url}"
        if _HIDDEN_BYTES not in session.sent[0][2]:
            return "create_run canary output missing redaction marker"
        if _HIDDEN_BYTES not in session.sent[1][2] or (
            "%5Bhidden%5D" not in session.sent[1][1] and HIDDEN not in session.sent[1][1]
        ):
            return "request_with_retries canary output missing redaction marker"

        # 3. Batched/multipart run serialization + run attachment drop (ls_operations._dumps_json + serialize_run_dict).
        uid = uuid.uuid4()
        op = ls_operations.serialize_run_dict(
            "post",
            {
                "id": uid,
                "trace_id": uid,
                "inputs": {"x": _CANARY_TOKEN},
                "attachments": {"note": ("text/plain", _CANARY_BYTES)},
            },
        )
        if op.inputs is None or _CANARY_BYTES in op.inputs or _HIDDEN_BYTES not in op.inputs:
            return "serialize_run_dict bypassed _dumps_json redaction"
        if op.attachments:
            return "serialize_run_dict did not drop run attachments"

        # 4. Example multipart serialization + example attachment drop (Client._prepare_multipart_data).
        ex = ls_schemas.ExampleCreate(
            id=uid,
            inputs={"x": _CANARY_TOKEN},
            attachments={"blob": ("application/octet-stream", _CANARY_BYTES)},
        )
        _, mp_data, opened = client._prepare_multipart_data([ex], include_dataset_id=False)
        try:
            mp_bytes = mp_data if isinstance(mp_data, bytes) else mp_data.to_bytes()
        finally:
            for fh in opened.values():
                fh.close()
        if _CANARY_BYTES in mp_bytes or _HIDDEN_BYTES not in mp_bytes:
            return "_prepare_multipart_data leaked canary or did not drop example attachments"

        # 5. RunTree distributed tracing headers (ls_run_trees._dumps_json).
        headers = ls_run_trees.RunTree(
            name="canary", run_type="chain", extra={"metadata": {"x": _CANARY_TOKEN}}
        ).to_headers()
        header_text = json.dumps(headers)
        if _CANARY_TOKEN in header_text or "hidden" not in header_text:
            return "RunTree.to_headers bypassed _dumps_json redaction"
        return None
    except Exception as exc:
        return f"unexpected error during canary check: {type(exc).__name__}: {exc}"
    finally:
        _VERIFYING = False
        if client is not None:
            handler = getattr(client, "_atexit_handler", None)
            if handler is not None:
                atexit.unregister(handler)
            client.cleanup(timeout=0)
        session.close()
        cache_clear = getattr(ls_utils.get_env_var, "cache_clear", None)
        if callable(cache_clear):
            cache_clear()


def install_langsmith_redaction() -> None:
    """Install and verify the single LangSmith upload chokepoint without reading keys or creating a global Client."""
    global _INSTALLED, _REDACTION_VERIFIED
    if _INSTALLED:
        return
    with _INSTALL_LOCK:
        if _INSTALLED:
            return
        orig_dumps_json = _unwrap_original(ls_serde.dumps_json)
        orig_request = _unwrap_original(ls_client.Client.request_with_retries)
        orig_serialize_run = _unwrap_original(ls_operations.serialize_run_dict)
        orig_prepare_mp = _unwrap_original(ls_client.Client._prepare_multipart_data)

        dumps_wrapper = _make_dumps_json(orig_dumps_json)
        request_wrapper = _make_request_with_retries(orig_request)
        serialize_wrapper = _make_serialize_run_dict(orig_serialize_run)
        prepare_mp_wrapper = _make_prepare_multipart_data(orig_prepare_mp)

        ls_serde.dumps_json = dumps_wrapper
        ls_operations._dumps_json = dumps_wrapper
        ls_client._dumps_json = dumps_wrapper
        ls_run_trees._dumps_json = dumps_wrapper
        ls_operations.serialize_run_dict = serialize_wrapper
        ls_client.serialize_run_dict = serialize_wrapper
        ls_client.Client.request_with_retries = request_wrapper  # type: ignore[method-assign]
        ls_client.Client._prepare_multipart_data = prepare_mp_wrapper  # type: ignore[method-assign]

        failure = _verify_redaction_interception()
        if failure is not None:
            _REDACTION_VERIFIED = False
            langsmith.configure(enabled=False)
            msg = (
                f"LangSmith trace redaction self-check failed ({failure}); "
                "tracing has been disabled so unredacted secrets cannot leave the process."
            )
            _logger.error(msg)
            warnings.warn(msg, RuntimeWarning, stacklevel=2)
        else:
            _REDACTION_VERIFIED = True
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
