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

from collections.abc import Sequence
import os
from typing import Literal, TypeVar

from langchain.chat_models import init_chat_model
from langchain_core.language_models import BaseChatModel, LanguageModelInput
from langchain_core.messages import BaseMessage
from langchain_core.runnables import Runnable
from pydantic import BaseModel, JsonValue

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

Tier = Literal["vision", "triage", "coding"]
Answer = TypeVar("Answer", bound=BaseModel)

TIER_CONFIG: dict[Tier, tuple[str, str, str, int]] = {
    "vision": ("VISION_MODEL", "OPENAI_VISION_MODEL", VISION_MODEL, 60),
    "triage": ("TRIAGE_MODEL", "OPENAI_TRIAGE_MODEL", TRIAGE_MODEL, 60),
    "coding": ("CODING_MODEL", "OPENAI_CODING_MODEL", CODING_MODEL, 120),
}


def _stage_env_var(stage: StageName) -> str:
    return f"{stage.value.upper()}_MODEL"


MODEL_ENV_VARS: tuple[str, ...] = tuple(
    dict.fromkeys(
        (
            *(env_var for primary, legacy, _, _ in TIER_CONFIG.values() for env_var in (primary, legacy)),
            *(_stage_env_var(stage) for stage in StageName),
        )
    )
)


def _stage_tier(stage: StageName) -> Tier:
    # mypy reports a missing return here when a new stage has no tier.
    match stage:
        case StageName.EXTRACT_INTENT | StageName.INVESTIGATE | StageName.REPRODUCE | StageName.CLASSIFY:
            return "triage"


def _resolve_tier(stage: StageName | str, has_image: bool = False) -> Tier:
    if has_image:
        return "vision"
    # Tests and tools also name a stage by its text. StageName(...) refuses text that names no stage.
    try:
        name = StageName(stage)
    except ValueError:
        supported = ", ".join(StageName)
        raise ValueError(f"Unknown stage {stage!r}; expected one of: {supported}") from None
    return _stage_tier(name)


def _normalize_spec(spec: str) -> str:
    if ":" not in spec:
        return f"openai:{spec}"
    provider, model_id = spec.split(":", 1)
    canonical = PROVIDER_ALIASES.get(provider, provider)
    return f"{canonical}:{model_id}"


def resolve_model_name(stage: StageName | str, has_image: bool = False) -> str:
    """Return the canonical `provider:model` identifier for a pipeline stage."""
    tier = _resolve_tier(stage, has_image=has_image)
    stage_env = None if has_image else os.getenv(_stage_env_var(StageName(stage)))
    primary_env, legacy_env, default_model, _ = TIER_CONFIG[tier]
    spec = stage_env or os.getenv(primary_env) or os.getenv(legacy_env) or default_model
    return _normalize_spec(spec)


def get_model_by_spec(
    spec: str,
    *,
    timeout: int = 60,
    max_retries: int = DEFAULT_MAX_RETRIES,
) -> BaseChatModel:
    """Instantiate a chat model from an explicit `provider:model` spec."""
    normalized = _normalize_spec(spec)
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
            timeout=timeout,
            max_retries=max_retries,
        )

    google_key = None
    if provider == "google_genai":
        google_key = os.getenv("GOOGLE_API_KEY") or os.getenv("GEMINI_API_KEY")
        if not google_key:
            raise ValueError(
                "GOOGLE_API_KEY or GEMINI_API_KEY must be set in .env to use google_genai: models."
            )

    try:
        if google_key:
            return init_chat_model(normalized, timeout=timeout, max_retries=max_retries, api_key=google_key)
        return init_chat_model(normalized, timeout=timeout, max_retries=max_retries)
    except ImportError as exc:
        extra = OPTIONAL_PROVIDER_EXTRAS.get(provider)
        hint = f" Install it with `uv sync --extra {extra}`." if extra else ""
        raise ImportError(f"Missing LangChain integration for provider '{provider}'.{hint}") from exc


def get_model(stage: StageName, has_image: bool = False) -> BaseChatModel:
    """Instantiate a chat model via LangChain's provider-agnostic init_chat_model."""
    tier = _resolve_tier(stage, has_image=has_image)
    _, _, _, default_timeout = TIER_CONFIG[tier]
    spec = resolve_model_name(stage, has_image=has_image)
    return get_model_by_spec(spec, timeout=default_timeout)


def structured_output(
    llm: BaseChatModel, schema: type[BaseModel]
) -> Runnable[LanguageModelInput, dict[str, JsonValue] | BaseModel | None]:
    """Wrap llm with schema-constrained output, using native json_schema on Anthropic.

    LangChain's own return type has no None, but a provider that sends an empty reply gives None.
    """
    # TODO: Remove once langchain-anthropic defaults with_structured_output() to
    # method="json_schema" (or adds claude-sonnet-5-6+ to _supports_forced_tool_choice
    # without unforced tool-call fallback). Tested against langchain-anthropic==1.9.1 / 1.9.2.
    from langchain_anthropic import ChatAnthropic

    if isinstance(llm, ChatAnthropic):
        return llm.with_structured_output(schema, method="json_schema")
    return llm.with_structured_output(schema)


def ask(llm: BaseChatModel, schema: type[Answer], messages: Sequence[BaseMessage], *, who: str) -> Answer:
    """Ask the model for one answer of the given schema. `who` names the asker when no answer comes.

    Every model answer enters the pipeline here. LangChain types it as a dict or any model, so it is
    parsed against the schema before a stage sees it.
    """
    answer = structured_output(llm, schema).invoke(messages)
    if answer is None:
        raise RuntimeError(f"{who} returned no structured {schema.__name__}.")
    return schema.model_validate(answer)
