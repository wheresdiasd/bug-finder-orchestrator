"""Central multi-provider model configuration across vision, triage, and coding tiers.

Swap providers by commenting/uncommenting the presets below, or override any tier
in `.env` (`VISION_MODEL`, `TRIAGE_MODEL`, `CODING_MODEL`). Bare names default to
`openai:`.

  Provider              Prefix             Install command         Default dep?
  --------------------  -----------------  ----------------------  ------------
  OpenAI (default)      openai:            -                       yes
  Google Gemini         google_genai:      -                       yes
  Anthropic             anthropic:         -                       yes
  OpenRouter            openrouter:        -                       yes
  Kimi (Moonshot AI)    kimi:              -                       yes
  Ollama (local)        ollama:            -                       yes
  Azure OpenAI          azure_openai:      -                       yes
  Groq                  groq:              uv sync --extra groq    no
  AWS Bedrock           bedrock_converse:  uv sync --extra bedrock no
"""

from __future__ import annotations

import os
from collections.abc import Callable
from pathlib import Path
from typing import Any, TypeVar

from langchain.chat_models import init_chat_model
from langchain_core.exceptions import OutputParserException

from src.orchestrator.schemas import StageName

# ── Active Tier Models (comment/uncomment a block below to swap) ────────────
# OpenAI (default; requires OPENAI_API_KEY)
VISION_MODEL = "openai:gpt-6-luna"
TRIAGE_MODEL = "openai:gpt-6-luna"
CODING_MODEL = "openai:gpt-6.1-terra"

# Google Gemini (requires GOOGLE_API_KEY in .env)
# VISION_MODEL = "google_genai:gemini-3.8-flash"
# TRIAGE_MODEL = "google_genai:gemini-3.8-flash"
# CODING_MODEL = "google_genai:gemini-3.8-pro"
# Lower-cost Gemini option:
# TRIAGE_MODEL = "google_genai:gemini-3.5-flash"
# TRIAGE_MODEL = "google_genai:gemini-3.5-flash-lite"

# Anthropic (requires ANTHROPIC_API_KEY in .env)
# VISION_MODEL = "anthropic:claude-haiku-5-5"
# TRIAGE_MODEL = "anthropic:claude-haiku-5-5"
# CODING_MODEL = "anthropic:claude-sonnet-5-6"

# OpenRouter (OpenAI-compatible; requires OPENROUTER_API_KEY in .env)
# VISION_MODEL = "openrouter:nvidia/nemotron-3.5-super-vl:free"
# TRIAGE_MODEL = "openrouter:nvidia/nemotron-3-ultra-550b-a55b:free"
# CODING_MODEL = "openrouter:nvidia/nemotron-3-ultra-550b-a55b:free"

# Kimi / Moonshot AI (OpenAI-compatible; requires KIMI_API_KEY in .env)
# TRIAGE_MODEL = "kimi:kimi-k3.1-pro-highspeed"
# CODING_MODEL = "kimi:kimi-k3.1-pro"

# Ollama local (no API key; requires Ollama running + `ollama pull qwen2.5:7b`)
# TRIAGE_MODEL = "ollama:qwen2.5:7b"

# Groq (install `uv sync --extra groq`; requires GROQ_API_KEY in .env)
# TRIAGE_MODEL = "groq:openai/gpt-oss-120b"

# Azure OpenAI (requires AZURE_OPENAI_API_KEY, AZURE_OPENAI_ENDPOINT, OPENAI_API_VERSION)
# TRIAGE_MODEL = "azure_openai:gpt-6-luna"

# AWS Bedrock (install `uv sync --extra bedrock`; requires AWS_ACCESS_KEY_ID, AWS_SECRET_ACCESS_KEY)
# CODING_MODEL = "bedrock_converse:global.anthropic.claude-sonnet-5-6"

OPENAI_COMPAT_PROVIDERS: dict[str, tuple[str, str]] = {
    "openrouter": ("OPENROUTER_API_KEY", "https://openrouter.ai/api/v1"),
    "kimi": ("KIMI_API_KEY", "https://api.moonshot.cn/v1"),
}
PROVIDER_ALIASES: dict[str, str] = {"gemini": "google_genai"}
OPTIONAL_PROVIDER_EXTRAS: dict[str, str] = {
    "groq": "groq",
    "bedrock_converse": "bedrock",
    "bedrock": "bedrock",
}
DEFAULT_MAX_RETRIES = 2

STAGE_TIERS: dict[StageName, str] = {
    StageName.EXTRACT_INTENT: "triage",
    StageName.INVESTIGATE: "triage",
    StageName.REPRODUCE: "triage",
    StageName.CLASSIFY: "triage",
    StageName.PLAN_FIX: "coding",
    StageName.FIX_VERIFY: "coding",
}

TIER_CONFIG: dict[str, tuple[str, str, str, int]] = {
    "vision": ("VISION_MODEL", "OPENAI_VISION_MODEL", VISION_MODEL, 60),
    "triage": ("TRIAGE_MODEL", "OPENAI_TRIAGE_MODEL", TRIAGE_MODEL, 60),
    "coding": ("CODING_MODEL", "OPENAI_CODING_MODEL", CODING_MODEL, 120),
}


def _resolve_tier(stage: StageName | str, has_image: bool = False) -> str:
    tier = "vision" if has_image else STAGE_TIERS.get(stage)  # type: ignore[arg-type]
    if tier is None:
        supported = ", ".join(s.value for s in STAGE_TIERS)
        raise ValueError(f"Unknown stage {stage!r}; expected one of: {supported}")
    return tier


def _normalize_spec(spec: str) -> str:
    if ":" not in spec:
        return f"openai:{spec}"
    provider, model_id = spec.split(":", 1)
    canonical = PROVIDER_ALIASES.get(provider, provider)
    return f"{canonical}:{model_id}"


def resolve_model_name(stage: StageName | str, has_image: bool = False) -> str:
    """Return the canonical `provider:model` identifier for a pipeline stage."""
    tier = _resolve_tier(stage, has_image=has_image)
    stage_key = stage.value if isinstance(stage, StageName) else str(stage)
    stage_env = None if has_image else os.getenv(f"{stage_key.upper()}_MODEL")
    primary_env, legacy_env, default_model, _ = TIER_CONFIG[tier]
    spec = stage_env or os.getenv(primary_env) or os.getenv(legacy_env) or default_model
    return _normalize_spec(spec)


def get_model_by_spec(
    spec: str,
    *,
    timeout: int = 60,
    max_retries: int = DEFAULT_MAX_RETRIES,
    **kwargs: Any,
) -> Any:
    """Instantiate a chat model from an explicit `provider:model` spec."""
    normalized = _normalize_spec(spec)
    options: dict[str, Any] = {
        "timeout": timeout,
        "max_retries": max_retries,
        **kwargs,
    }
    provider, model_id = normalized.split(":", 1)

    if provider in OPENAI_COMPAT_PROVIDERS:
        env_key, base_url = OPENAI_COMPAT_PROVIDERS[provider]
        api_key = os.getenv(env_key)
        if not api_key:
            raise ValueError(f"{env_key} must be set in .env to use {provider}: models.")
        return init_chat_model(
            model_id,
            model_provider="openai",
            base_url=base_url,
            api_key=api_key,
            **options,
        )

    if provider == "google_genai":
        api_key = os.getenv("GOOGLE_API_KEY") or os.getenv("GEMINI_API_KEY")
        if not api_key:
            raise ValueError(
                "GOOGLE_API_KEY or GEMINI_API_KEY must be set in .env to use google_genai: models."
            )
        options.setdefault("api_key", api_key)

    try:
        return init_chat_model(normalized, **options)
    except ImportError as exc:
        extra = OPTIONAL_PROVIDER_EXTRAS.get(provider)
        hint = f" Install it with `uv sync --extra {extra}`." if extra else ""
        raise ImportError(f"Missing LangChain integration for provider '{provider}'.{hint}") from exc


def get_model(stage: StageName | str, has_image: bool = False, **kwargs: Any) -> Any:
    """Instantiate a chat model via LangChain's provider-agnostic init_chat_model."""
    tier = _resolve_tier(stage, has_image=has_image)
    _, _, _, default_timeout = TIER_CONFIG[tier]
    spec = resolve_model_name(stage, has_image=has_image)
    return get_model_by_spec(
        spec,
        timeout=kwargs.pop("timeout", default_timeout),
        max_retries=kwargs.pop("max_retries", DEFAULT_MAX_RETRIES),
        **kwargs,
    )


_T = TypeVar("_T")
_SRC_ROOT = Path(__file__).resolve().parents[1]


class ExternalCallError(RuntimeError):
    """An outside model, parser, or runner call failed."""

    def __init__(self, cause: Exception) -> None:
        super().__init__(str(cause) or type(cause).__name__)
        self.cause = cause
        self.error_type = type(cause).__name__


def _traceback_has_internal_frame(tb: Any, *, skip_first: bool) -> bool:
    frame_tb = tb.tb_next if (skip_first and tb is not None) else tb
    while frame_tb is not None:
        filename = frame_tb.tb_frame.f_code.co_filename
        if filename and not filename.startswith("<"):
            path = Path(filename).resolve()
            if path.is_relative_to(_SRC_ROOT):
                return True
            if path.name == "tool_node.py" and "langgraph" in path.parts:
                return True
        frame_tb = frame_tb.tb_next
    return False


def _is_internal_bug(exc: Exception) -> bool:
    """Return True when an exception came from repo `src/` code, LangGraph's tool node, or AssertionError."""
    if isinstance(exc, AssertionError):
        return True
    if _traceback_has_internal_frame(exc.__traceback__, skip_first=True):
        return True
    seen: set[int] = {id(exc)}
    cause = exc.__cause__
    while isinstance(cause, BaseException) and id(cause) not in seen:
        seen.add(id(cause))
        if isinstance(cause, AssertionError) or _traceback_has_internal_frame(cause.__traceback__, skip_first=False):
            return True
        cause = cause.__cause__
    return False


def call_outside(
    fn: Callable[..., _T],
    *args: Any,
    passthrough: tuple[type[BaseException], ...] = (),
    **kwargs: Any,
) -> _T:
    """Run one outside boundary call, turning external failures into ExternalCallError.

    KeyboardInterrupt, SystemExit, StopIteration, AssertionError, and exceptions originating
    in this repository's `src/` code or LangGraph's tool execution node pass through untouched.
    """
    try:
        return fn(*args, **kwargs)
    except (ExternalCallError, StopIteration):
        raise
    except Exception as exc:
        if (passthrough and isinstance(exc, passthrough)) or _is_internal_bug(exc):
            raise
        raise ExternalCallError(exc) from exc


def structured_output(llm: Any, schema: type[Any]) -> Any:
    """Wrap llm with schema-constrained output, using native json_schema on Anthropic."""
    # TODO: Remove once langchain-anthropic defaults with_structured_output() to
    # method="json_schema" (or adds claude-sonnet-5-6+ to _supports_forced_tool_choice
    # without unforced tool-call fallback). Tested against langchain-anthropic==1.9.1 / 1.9.2.
    try:
        from langchain_anthropic import ChatAnthropic
    except ImportError:
        ChatAnthropic = ()  # type: ignore[assignment,misc]

    if isinstance(llm, ChatAnthropic):
        return llm.with_structured_output(schema, method="json_schema")
    return llm.with_structured_output(schema)


def invoke_structured(llm: Any, schema: type[_T], messages: list[Any]) -> _T:
    """Invoke a schema-constrained model, wrapping only outside-call failures in ExternalCallError."""
    runnable = structured_output(llm, schema)
    result = call_outside(runnable.invoke, messages)
    if result is None:
        raise ExternalCallError(OutputParserException(f"Model returned no structured {schema.__name__}."))
    return result
