"""Shared LangSmith tracing setup with secret and inline-image redaction."""

from __future__ import annotations

import functools
import re
import threading
from collections.abc import Callable
from typing import Any, Literal, ParamSpec, TypeVar, cast

import langsmith
from langsmith import run_trees as rt
from langsmith import utils as ls_utils
from langsmith.run_helpers import get_tracing_context, traceable

from src.orchestrator.redaction import hide_secrets

IMAGE_HIDDEN = "[image hidden]"
_DATA_IMAGE_URI = re.compile(
    r"data:image/[A-Za-z0-9.+-]+(?:;[A-Za-z0-9=+._-]+)*;base64,[A-Za-z0-9+/=_-]+",
    re.IGNORECASE,
)

RunType = Literal["tool", "chain", "llm", "retriever", "embedding", "prompt", "parser"]
P = ParamSpec("P")
R = TypeVar("R")

_CLIENT_LOCK = threading.Lock()
_LANGSMITH_CLIENT = langsmith.Client


def _redact_extra_run_fields(run: dict[str, Any]) -> dict[str, Any]:
    """Redact run fields that LangSmith's built-in anonymizer hooks do not visit."""
    cleaned = dict(run)
    for field_name in ("serialized", "extra", "tags", "events", "name"):
        if cleaned.get(field_name) is not None:
            cleaned[field_name] = redact_trace(cleaned[field_name])
    return cleaned


class _RedactingClient(langsmith.Client):
    """LangSmith Client that redacts every run field, not only inputs/outputs/error/metadata."""

    def __init__(self, **kwargs: Any) -> None:
        kwargs.setdefault("anonymizer", redact_trace)
        super().__init__(**kwargs)

    def _run_transform(self, run: Any, update: bool = False, copy: bool = False) -> dict[str, Any]:
        transformed = super()._run_transform(run, update=update, copy=copy)
        return _redact_extra_run_fields(transformed)

    def _update_run(self, run_update: dict[str, Any], *args: Any, **kwargs: Any) -> None:
        super()._update_run(_redact_extra_run_fields(run_update), *args, **kwargs)


def _is_data_image_uri(value: Any) -> bool:
    return isinstance(value, str) and value.lower().startswith("data:image/")


def _strip_images(value: Any) -> Any:
    """Return a copy of a JSON-ready value with inline image data replaced by IMAGE_HIDDEN."""
    if isinstance(value, str):
        return _DATA_IMAGE_URI.sub(IMAGE_HIDDEN, value)
    if isinstance(value, (list, tuple)):
        return [_strip_images(item) for item in value]
    if not isinstance(value, dict):
        return value

    block_type = value.get("type")
    if block_type == "image_url":
        image_url = value.get("image_url")
        if isinstance(image_url, dict) and _is_data_image_uri(image_url.get("url")):
            return {
                **{_strip_images(k): _strip_images(v) for k, v in value.items() if k != "image_url"},
                "image_url": {
                    **{_strip_images(k): _strip_images(v) for k, v in image_url.items() if k != "url"},
                    "url": IMAGE_HIDDEN,
                },
            }
        if _is_data_image_uri(image_url):
            return {
                **{_strip_images(k): _strip_images(v) for k, v in value.items() if k != "image_url"},
                "image_url": IMAGE_HIDDEN,
            }

    if block_type == "image":
        cleaned: dict[Any, Any] = {}
        for k, v in value.items():
            if k in ("base64", "data") and isinstance(v, str):
                cleaned[k] = IMAGE_HIDDEN
            elif (
                k == "source"
                and isinstance(v, dict)
                and v.get("type") == "base64"
                and isinstance(v.get("data"), str)
            ):
                cleaned[k] = {
                    **{_strip_images(sk): _strip_images(sv) for sk, sv in v.items() if sk != "data"},
                    "data": IMAGE_HIDDEN,
                }
            else:
                cleaned[_strip_images(k)] = _strip_images(v)
        return cleaned

    inline = value.get("inline_data")
    if (
        isinstance(inline, dict)
        and isinstance(inline.get("mime_type"), str)
        and inline["mime_type"].lower().startswith("image/")
        and isinstance(inline.get("data"), str)
    ):
        return {
            **{_strip_images(k): _strip_images(v) for k, v in value.items() if k != "inline_data"},
            "inline_data": {
                **{_strip_images(sk): _strip_images(sv) for sk, sv in inline.items() if sk != "data"},
                "data": IMAGE_HIDDEN,
            },
        }

    return {_strip_images(k): _strip_images(v) for k, v in value.items()}


def redact_trace(value: Any) -> Any:
    """Strip inline image payloads and hide secrets before trace data leaves the process."""
    return hide_secrets(_strip_images(value))


def create_tracing_client(**kwargs: Any) -> langsmith.Client:
    """Create a LangSmith Client that always redacts secrets and inline images."""
    kwargs.setdefault("anonymizer", redact_trace)
    if langsmith.Client is _LANGSMITH_CLIENT:
        return _RedactingClient(**kwargs)
    return langsmith.Client(**kwargs)


def ensure_tracing_client() -> langsmith.Client | None:
    """Install one shared redacting LangSmith client lazily once tracing is actually enabled."""
    if not ls_utils.tracing_is_enabled():
        return None
    ctx_client = get_tracing_context().get("client")
    if ctx_client is not None and getattr(ctx_client, "_anonymizer", None) is redact_trace:
        return ctx_client
    current = rt._CLIENT
    if current is not None and getattr(current, "_anonymizer", None) is redact_trace:
        return current
    with _CLIENT_LOCK:
        current = rt._CLIENT
        if current is None or getattr(current, "_anonymizer", None) is not redact_trace:
            langsmith.configure(client=create_tracing_client())
        return rt._CLIENT


def traced(*, name: str, run_type: RunType = "chain") -> Callable[[Callable[P, R]], Callable[P, R]]:
    """Decorate a function with LangSmith tracing through the shared redacting client."""

    def _decorate(func: Callable[P, R]) -> Callable[P, R]:
        wrapped = cast(Callable[P, R], traceable(name=name, run_type=run_type)(func))

        @functools.wraps(func)
        def _inner(*args: P.args, **kwargs: P.kwargs) -> R:
            ensure_tracing_client()
            return wrapped(*args, **kwargs)

        return _inner

    return _decorate
