"""Central model configuration across vision, triage, and coding tiers.

Swap models by commenting/uncommenting the presets below, or override any tier
in `.env` (`VISION_MODEL`, `TRIAGE_MODEL`, `CODING_MODEL`). Bare names default
to `openai:`.
"""

from __future__ import annotations

import os
from typing import Any

from langchain.chat_models import init_chat_model

from src.orchestrator.schemas import StageName

# ── Active Tier Models (comment/uncomment presets below to swap) ────────────
# OpenAI (default; requires OPENAI_API_KEY)
VISION_MODEL = "openai:gpt-6-luna"
TRIAGE_MODEL = "openai:gpt-6-luna"
CODING_MODEL = "openai:gpt-6.1-terra"

# OpenRouter (uses langchain-openai; requires OPENROUTER_API_KEY in .env)
# VISION_MODEL = "openrouter:nvidia/nemotron-3.5-super-vl:free"
# TRIAGE_MODEL = "openrouter:nvidia/nemotron-3-ultra-550b-a55b:free"
# CODING_MODEL = "openrouter:nvidia/nemotron-3-ultra-550b-a55b:free"

# Anthropic (requires `uv add langchain-anthropic` + ANTHROPIC_API_KEY)
# VISION_MODEL = "anthropic:claude-haiku-4-5"
# TRIAGE_MODEL = "anthropic:claude-haiku-4-5"
# CODING_MODEL = "anthropic:claude-sonnet-5-5"

# Google Gemini (requires `uv add langchain-google-genai` + GOOGLE_API_KEY)
# VISION_MODEL = "google_genai:gemini-3.8-flash"
# TRIAGE_MODEL = "google_genai:gemini-3.8-flash"
# CODING_MODEL = "google_genai:gemini-3.8-pro"

# Groq (requires `uv add langchain-groq` + GROQ_API_KEY)
# TRIAGE_MODEL = "groq:llama-3.3-70b-versatile"

# Ollama local (requires `uv add langchain-ollama` + Ollama app running)
# TRIAGE_MODEL = "ollama:qwen2.5:7b"

OPENROUTER_BASE_URL = "https://openrouter.ai/api/v1"
DEFAULT_MAX_RETRIES = 2

STAGE_TIERS: dict[StageName, str] = {
    StageName.EXTRACT_INTENT: "triage",
    StageName.INVESTIGATE: "triage",
    StageName.REPRODUCE: "triage",
    StageName.CLASSIFY: "triage",
    StageName.REPRO_CLASSIFY: "triage",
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


def resolve_model_name(stage: StageName | str, has_image: bool = False) -> str:
    """Return the configured `provider:model` identifier for a pipeline stage."""
    tier = _resolve_tier(stage, has_image=has_image)
    primary_env, legacy_env, default_model, _ = TIER_CONFIG[tier]
    spec = os.getenv(primary_env) or os.getenv(legacy_env) or default_model
    return spec if ":" in spec else f"openai:{spec}"


def get_model(stage: StageName | str, has_image: bool = False, **kwargs: Any) -> Any:
    """Instantiate a chat model via LangChain's provider-agnostic init_chat_model."""
    tier = _resolve_tier(stage, has_image=has_image)
    _, _, _, default_timeout = TIER_CONFIG[tier]
    options: dict[str, Any] = {
        "timeout": default_timeout,
        "max_retries": DEFAULT_MAX_RETRIES,
        **kwargs,
    }
    spec = resolve_model_name(stage, has_image=has_image)
    if spec.startswith("openrouter:"):
        api_key = os.getenv("OPENROUTER_API_KEY")
        if not api_key:
            raise ValueError("OPENROUTER_API_KEY must be set in .env to use openrouter: models.")
        return init_chat_model(
            spec.removeprefix("openrouter:"),
            model_provider="openai",
            base_url=OPENROUTER_BASE_URL,
            api_key=api_key,
            **options,
        )
    return init_chat_model(spec, **options)
