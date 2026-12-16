"""Model routing across vision, fast triage, and coding tiers."""

import os

from langchain_openai import ChatOpenAI

from src.orchestrator.schemas import StageName

STAGE_TIERS: dict[StageName, str] = {
    StageName.EXTRACT_INTENT: "triage",
    StageName.INVESTIGATE: "triage",
    StageName.REPRODUCE: "triage",
    StageName.CLASSIFY: "triage",
    StageName.REPRO_CLASSIFY: "triage",
    StageName.PLAN_FIX: "coding",
    StageName.FIX_VERIFY: "coding",
}

TIER_DEFAULTS: dict[str, tuple[str, str]] = {
    "vision": ("OPENAI_VISION_MODEL", "gpt-6-luna"),
    "triage": ("OPENAI_TRIAGE_MODEL", "gpt-6-luna"),
    "coding": ("OPENAI_CODING_MODEL", "gpt-6.1-terra"),
}


def resolve_model_name(stage: StageName | str, has_image: bool = False) -> str:
    """Return the configured OpenAI model name for a pipeline stage."""
    tier = "vision" if has_image else STAGE_TIERS.get(stage)  # type: ignore[arg-type]
    if tier is None:
        supported = ", ".join(s.value for s in STAGE_TIERS)
        raise ValueError(f"Unknown stage {stage!r}; expected one of: {supported}")
    env_var, default_model = TIER_DEFAULTS[tier]
    return os.getenv(env_var) or default_model


def get_model(stage: StageName | str, has_image: bool = False) -> ChatOpenAI:
    """Instantiate a ChatOpenAI client routed to the appropriate tier."""
    return ChatOpenAI(model=resolve_model_name(stage, has_image=has_image))
