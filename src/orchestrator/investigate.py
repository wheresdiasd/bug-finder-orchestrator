"""Investigate stage: read-only search for the code behind a step that failed on the page."""

from __future__ import annotations

from pathlib import Path
import traceback
from typing import Any

from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langgraph.errors import GraphRecursionError
from langsmith import traceable

from src.orchestrator.event_logger import EventLogger, safe_error_text
from src.orchestrator.models import get_model, structured_output
from src.orchestrator.prompt_registry import load_prompt, stamp_prompt_metadata
from src.orchestrator.repo_agent import (
    build_investigate_system_prompt,
    create_repo_agent,
    load_architecture_doc_with_path,
)
from src.orchestrator.schemas import EventType, RunStatus, StageName
from src.orchestrator.stage2_prompts import (
    INVESTIGATE_SUMMARIZE_INSTRUCTION,
    build_investigate_user_message,
    build_quote_problem_message,
)
from src.orchestrator.stage2_schemas import CodeCause, CodeQuote, DiagnosticReport, WayResult
from src.orchestrator.state import SharedState

PROMPT_ID = "investigate_codebase"
# Shorter quotes, such as a closing bracket, are in every file and prove nothing.
MIN_QUOTE_CHARS = 10


def _log(logger: EventLogger | None, run_id: str, event: EventType, payload: dict[str, Any]) -> None:
    if logger is not None:
        logger.log(run_id, StageName.INVESTIGATE, event, payload)


def _message_content_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(
            item["text"] if isinstance(item, dict) and isinstance(item.get("text"), str) else str(item)
            for item in content
        )
    return str(content)


def _replace_tool_content(msg: Any, new_content: str) -> Any:
    if hasattr(msg, "model_copy"):
        return msg.model_copy(update={"content": new_content})
    return ToolMessage(
        content=new_content,
        tool_call_id=getattr(msg, "tool_call_id", "unknown"),
        name=getattr(msg, "name", None),
    )


def _compact_messages_for_summary(
    messages: list[Any],
    *,
    max_tool_chars: int = 8_000,
    max_total_chars: int = 60_000,
) -> list[Any]:
    """Compact oversized ToolMessage payloads while preserving HumanMessage and AIMessage content."""
    compacted: list[Any] = []
    tool_indices: list[int] = []
    lengths: list[int] = []

    for idx, msg in enumerate(messages):
        is_tool = isinstance(msg, ToolMessage) or getattr(msg, "type", None) == "tool"
        text = _message_content_text(getattr(msg, "content", ""))
        if is_tool:
            tool_indices.append(idx)
            if len(text) > max_tool_chars:
                text = f"{text[:max_tool_chars]}\n...[compacted {len(text) - max_tool_chars} chars]"
                msg = _replace_tool_content(msg, text)
        compacted.append(msg)
        lengths.append(len(text))

    total_chars = sum(lengths)
    if total_chars > max_total_chars:
        for idx in tool_indices:
            if total_chars <= max_total_chars:
                break
            msg = compacted[idx]
            tool_name = getattr(msg, "name", None) or "tool"
            tool_id = getattr(msg, "tool_call_id", None) or "unknown"
            placeholder = f"[compacted earlier {tool_name} output id={tool_id}]"
            if len(placeholder) < lengths[idx]:
                compacted[idx] = _replace_tool_content(msg, placeholder)
                total_chars -= lengths[idx] - len(placeholder)
                lengths[idx] = len(placeholder)

    return compacted


def _summarize(llm: Any, messages: list[Any]) -> CodeCause:
    summary = structured_output(llm, CodeCause).invoke(_compact_messages_for_summary(messages))
    if summary is None:
        raise RuntimeError("Investigate stage returned no structured CodeCause.")
    return summary


def _search(agent: Any, messages: list[Any], recursion_limit: int) -> tuple[list[Any], bool]:
    """Run the search; return its messages and whether it was cut off by the step limit."""
    found = messages
    try:
        for step in agent.stream(
            {"messages": messages}, config={"recursion_limit": recursion_limit}, stream_mode="values"
        ):
            found = step["messages"]
    except GraphRecursionError:
        # A tool call that never got its answer is rejected by model providers.
        while found and getattr(found[-1], "tool_calls", None):
            found = found[:-1]
        return found, True
    return found, False


def _one_line(text: str) -> str:
    return " ".join(text.split())


def _resolve_source_file(root: Path, file_path: str) -> Path | None:
    """Return resolved source path strictly inside root, or None for invalid or non-source paths."""
    try:
        path = (root / file_path.lstrip("/")).resolve()
        if not path.is_relative_to(root) or not path.is_file() or path.suffix == ".md":
            return None
    except (OSError, ValueError, RuntimeError):
        return None
    return path


def _quote_problem(root: Path, place: CodeQuote) -> str | None:
    """Return why the quote doesn't prove its file, or None when it does. A guess can't name a file."""
    path = _resolve_source_file(root, place.file)
    if path is None:
        return "that is not a source file in this repository"
    quote = _one_line(place.quote)
    if len(quote) < MIN_QUOTE_CHARS:
        return f"it is too short, because many files contain it. Quote a line of at least {MIN_QUOTE_CHARS} characters"
    try:
        content = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return "that is not a source file in this repository"
    if quote not in _one_line(content):
        return "that text is not in that file"
    return None


def _confirmed(root: Path, answer: CodeCause) -> list[CodeQuote]:
    confirmed: list[CodeQuote] = []
    for place in answer.causes:
        if _quote_problem(root, place) is not None:
            continue
        resolved = _resolve_source_file(root, place.file)
        if resolved is not None:
            confirmed.append(place.model_copy(update={"file": resolved.relative_to(root).as_posix()}))
    return confirmed


@traceable(name="stage2_investigate", run_type="chain")
def run_investigate(
    state: SharedState,
    repo_root: str | Path,
    shown: WayResult,
    diagnosis: DiagnosticReport,
    tried: list[str],
    feature_map: str = "",
    model: Any = None,
    logger: EventLogger | None = None,
    max_turns: int = 8,
    prompt_version: str | None = None,
) -> CodeCause:
    """Find the code behind the failed step. Only places with a confirmed quote are returned."""
    intent = state.get("intent")
    if intent is None:
        raise ValueError("Investigate stage requires state['intent'] from Stage 1.")

    root = Path(repo_root).resolve()
    run_id = state["run_id"]
    recursion_limit = max(12, max_turns * 2 + 6)
    prompt = load_prompt(PROMPT_ID, version=prompt_version)
    arch_text, arch_path = load_architecture_doc_with_path(root)
    _log(logger, run_id, EventType.STAGE_STARTED, {
        "repo_root": str(root), "architecture_doc_path": arch_path, **stamp_prompt_metadata(prompt),
    })

    try:
        llm = model or get_model(StageName.INVESTIGATE)
        system_prompt = build_investigate_system_prompt(
            prompt.body, arch_doc=arch_text, arch_path=arch_path, feature_map=feature_map
        )
        agent = create_repo_agent(root, llm, system_prompt=system_prompt, read_only=True)
        question = build_investigate_user_message(intent, shown, diagnosis, tried, max_turns=max_turns)
        messages, cut_off = _search(agent, [question], recursion_limit)
        # A search that runs out of steps still knows which files it read, so use that.
        messages = messages + [HumanMessage(content=INVESTIGATE_SUMMARIZE_INSTRUCTION)]
        answers = [_summarize(llm, messages)]
        if answers[0].causes and not _confirmed(root, answers[0]):
            problems = [f"{p.file}, quote `{p.quote}`: {_quote_problem(root, p)}." for p in answers[0].causes]
            messages += [AIMessage(content=answers[0].model_dump_json()), build_quote_problem_message(problems)]
            answers.append(_summarize(llm, messages))
    except Exception as exc:
        state["status"] = RunStatus.FAILED
        _log(logger, run_id, EventType.STAGE_FAILED, {
            "error_type": type(exc).__name__,
            "error": safe_error_text(exc),
            "traceback": "".join(traceback.format_exception(exc)),
        })
        raise

    cause = answers[-1].model_copy(update={"causes": _confirmed(root, answers[-1])})
    _log(logger, run_id, EventType.STAGE_COMPLETED, {
        **cause.model_dump(mode="json"),
        "dropped": [p.model_dump(mode="json") for a in answers for p in a.causes if _quote_problem(root, p)],
        "cut_off": cut_off,
    })
    return cause
