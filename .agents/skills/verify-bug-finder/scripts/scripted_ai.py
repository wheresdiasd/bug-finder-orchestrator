#!/usr/bin/env python3
"""Scripted AI entrypoint for free end-to-end verification.

Runs inside the bug-finder container without reading real API keys or Google
credentials. Monkeypatches get_model across the orchestrator stages to return
deterministic responses matching fixtures/mini-site/feature_map.md plus
realistic token usage metadata, then runs src.orchestrator.cli.main().
"""

from __future__ import annotations

import os
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from typing import Any

from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langchain_core.runnables import RunnableLambda
from pydantic import BaseModel

from src.orchestrator import classify, cli, investigate, models, reproduce, stage1_intent
from src.orchestrator.schemas import ReportSummary, StageName
from src.orchestrator.stage2_schemas import (
    CheckPlan,
    CodeQuote,
    FailureOpinion,
    ProblemMatch,
    Step,
    StepAction,
    SuspectedCode,
    TriageTag,
    WayIn,
)

PLANTED_FILE = "app.js"
PLANTED_QUOTE = 'joinBtn.addEventListener("click", () => {'

_BUG_KEYWORDS = (
    "waitlist",
    "join",
    "button",
    "click",
    "bug",
    "broken",
    "nothing happened",
    "dialog",
    "error",
    "fail",
)

_STAGE_MODELS: dict[str, str] = {
    StageName.EXTRACT_INTENT.value: "claude-haiku-5-5",
    StageName.REPRODUCE.value: "claude-sonnet-5-6",
    StageName.CLASSIFY.value: "claude-haiku-5-5",
    StageName.INVESTIGATE.value: "gemini-3.5-flash-lite",
}

_STAGE_USAGE: dict[str, dict[str, Any]] = {
    StageName.EXTRACT_INTENT.value: {
        "input_tokens": 320,
        "output_tokens": 64,
        "total_tokens": 384,
        "input_token_details": {"cache_read": 0, "cache_creation": 0},
    },
    StageName.REPRODUCE.value: {
        "input_tokens": 1100,
        "output_tokens": 140,
        "total_tokens": 1240,
        "input_token_details": {"cache_read": 0, "cache_creation": 0},
    },
    StageName.CLASSIFY.value: {
        "input_tokens": 900,
        "output_tokens": 95,
        "total_tokens": 995,
        "input_token_details": {"cache_read": 0, "cache_creation": 0},
    },
    StageName.INVESTIGATE.value: {
        "input_tokens": 1400,
        "output_tokens": 120,
        "total_tokens": 1520,
        "input_token_details": {"cache_read": 0},
    },
}

_INVESTIGATE_TOOL_USAGE: dict[str, Any] = {
    "input_tokens": 800,
    "output_tokens": 60,
    "total_tokens": 860,
    "input_token_details": {"cache_read": 0},
}


def _human_text(messages: Sequence[BaseMessage]) -> str:
    """Extract plain text from the last HumanMessage."""
    for message in reversed(messages):
        if isinstance(message, HumanMessage) or getattr(message, "type", None) == "human":
            content = message.content
            if isinstance(content, str):
                return content
            if isinstance(content, list):
                parts = [
                    block.get("text", "") if isinstance(block, dict) else str(block)
                    for block in content
                ]
                return "\n".join(parts)
            return str(content)
    return ""


def _is_bug_text(text: str) -> bool:
    lowered = text.lower()
    return any(keyword in lowered for keyword in _BUG_KEYWORDS)


def _break_plan_enabled(override: bool | None = None) -> bool:
    if override is not None:
        return override
    return os.environ.get("BF_SCRIPTED_BREAK_PLAN", "").strip().lower() in {"1", "true", "yes"}


def _answer_for_schema(
    schema: type[BaseModel],
    messages: Sequence[BaseMessage],
    *,
    break_plan: bool,
) -> BaseModel:
    if schema is ReportSummary:
        text = _human_text(messages)
        if _is_bug_text(text):
            return ReportSummary(
                is_bug_report=True,
                page="/",
                expected_behavior="Clicking Join the waitlist opens the waitlist dialog.",
                actual_behavior="Nothing happens when clicking Join the waitlist.",
                possible_failure="The join-btn click handler fails to reveal join-dialog.",
                missing_info=[],
            )
        return ReportSummary(
            is_bug_report=False,
            page="",
            expected_behavior="",
            actual_behavior="",
            possible_failure="",
            missing_info=[],
        )

    if schema is CheckPlan:
        if break_plan:
            return CheckPlan(
                ways_in=[
                    WayIn(
                        label="visible hero check",
                        route="/",
                        steps=[Step(action=StepAction.SEE, name="hero-heading")],
                    )
                ],
                then=[Step(action=StepAction.SEE, name="join-btn")],
            )
        return CheckPlan(
            ways_in=[
                WayIn(
                    label="main join button",
                    route="/",
                    steps=[
                        Step(action=StepAction.CLICK, name="join-btn"),
                        Step(action=StepAction.SEE, name="join-dialog"),
                    ],
                )
            ],
            then=[Step(action=StepAction.SEE, name="join-email")],
        )

    if schema is FailureOpinion:
        return FailureOpinion(
            problem_match=ProblemMatch.SAME_PROBLEM,
            triage_tag=TriageTag.UI_FUNCTIONAL,
            confidence=0.95,
            evidence_summary=(
                "Clicking join-btn failed at 'see join-dialog' because join-dialog remained hidden."
            ),
        )

    if schema is SuspectedCode:
        return SuspectedCode(
            causes=[
                CodeQuote(
                    file=PLANTED_FILE,
                    quote=PLANTED_QUOTE,
                    why="The click handler for join-btn has an empty body and never reveals join-dialog.",
                )
            ],
            reason="app.js registers an empty click listener on join-btn without opening join-dialog.",
        )

    raise ValueError(f"Unsupported scripted schema: {schema.__name__}")


class _StructuredScriptedModel(BaseChatModel):
    """Emits a deterministic JSON answer via BaseChatModel so usage callbacks fire."""

    model_name: str
    usage_payload: dict[str, Any]
    schema_cls: type[BaseModel]
    break_plan: bool = False

    def _generate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: Any = None,
        **kwargs: Any,
    ) -> ChatResult:
        answer = _answer_for_schema(self.schema_cls, messages, break_plan=self.break_plan)
        msg = AIMessage(
            content=answer.model_dump_json(),
            usage_metadata=dict(self.usage_payload),
            response_metadata={"model_name": self.model_name},
        )
        return ChatResult(generations=[ChatGeneration(message=msg)])

    @property
    def _llm_type(self) -> str:
        return "scripted-structured"


class ScriptedChatModel(BaseChatModel):
    """Deterministic BaseChatModel for all orchestrator stages with usage metadata."""

    stage_name: str
    model_name: str
    usage_payload: dict[str, Any]
    break_plan: bool = False

    def _generate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: Any = None,
        **kwargs: Any,
    ) -> ChatResult:
        has_tool_reply = any(getattr(m, "type", None) == "tool" for m in messages)
        if not has_tool_reply:
            msg = AIMessage(
                content="",
                tool_calls=[
                    {
                        "id": "scripted-read-app",
                        "name": "read_file",
                        "args": {"file_path": f"/{PLANTED_FILE}"},
                    }
                ],
                usage_metadata=dict(_INVESTIGATE_TOOL_USAGE),
                response_metadata={"model_name": self.model_name},
            )
        else:
            msg = AIMessage(
                content="Read /app.js and confirmed join-btn has an empty click listener.",
                usage_metadata=dict(_INVESTIGATE_TOOL_USAGE),
                response_metadata={"model_name": self.model_name},
            )
        return ChatResult(generations=[ChatGeneration(message=msg)])

    def bind_tools(self, tools: Any, **kwargs: Any) -> ScriptedChatModel:
        return self

    def with_structured_output(self, schema: type[BaseModel], **kwargs: Any) -> Any:
        caller = _StructuredScriptedModel(
            model_name=self.model_name,
            usage_payload=dict(self.usage_payload),
            schema_cls=schema,
            break_plan=self.break_plan,
        )
        return caller | RunnableLambda(lambda msg: schema.model_validate_json(str(msg.content)))

    @property
    def _llm_type(self) -> str:
        return f"scripted-{self.stage_name}"


_StructuredScriptedModel.model_rebuild(_types_namespace=globals())
ScriptedChatModel.model_rebuild(_types_namespace=globals())


def build_scripted_model(stage: StageName | str, *, break_plan: bool | None = None) -> ScriptedChatModel:
    """Create the deterministic model for one pipeline stage."""
    key = stage.value if isinstance(stage, StageName) else str(stage)
    model_name = _STAGE_MODELS.get(key, "claude-haiku-5-5")
    usage_payload = _STAGE_USAGE.get(key, _STAGE_USAGE[StageName.EXTRACT_INTENT.value])
    return ScriptedChatModel(
        stage_name=key,
        model_name=model_name,
        usage_payload=dict(usage_payload),
        break_plan=_break_plan_enabled(break_plan),
    )


@contextmanager
def patched_scripted_models(*, break_plan: bool | None = None) -> Iterator[None]:
    """Patch get_model across every orchestrator stage, restoring originals on exit."""
    target_modules = (models, stage1_intent, reproduce, classify, investigate)
    originals = [(mod, mod.get_model) for mod in target_modules]

    def _pick(stage: StageName, has_image: bool = False) -> BaseChatModel:
        return build_scripted_model(stage, break_plan=break_plan)

    for mod in target_modules:
        mod.get_model = _pick  # type: ignore[assignment]
    try:
        yield
    finally:
        for mod, original in originals:
            mod.get_model = original  # type: ignore[assignment]


def main(argv: list[str] | None = None) -> int:
    """Run the real orchestrator CLI against scripted models without loading real keys."""
    with patched_scripted_models():
        return cli.main(argv)


if __name__ == "__main__":
    raise SystemExit(main())
