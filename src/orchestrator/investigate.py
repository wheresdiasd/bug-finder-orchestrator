"""Investigate stage: read-only search for the code behind a step that failed on the page."""

from __future__ import annotations

from pathlib import Path

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, ToolMessage
from langgraph.errors import GraphRecursionError

from src.orchestrator.event_logger import EventLogger, failure_logged, log_stage
from src.orchestrator.models import ask, get_model, resolve_model_name
from src.orchestrator.prompt_registry import load_prompt, stamp_prompt_metadata
from src.orchestrator.repo_agent import (
    RepoAgent,
    build_investigate_system_prompt,
    create_repo_agent,
    load_architecture_doc_with_path,
)
from src.orchestrator.schemas import EventType, StageName
from src.orchestrator.stage2_prompts import (
    INVESTIGATE_SUMMARIZE_INSTRUCTION,
    build_investigate_user_message,
    build_quote_problem_message,
)
from src.orchestrator.stage2_schemas import Attempt, CodeQuote, FailureOpinion, QuoteCheckedCode, SuspectedCode
from src.orchestrator.state import SharedState, start_step, track_stage
from src.orchestrator.tracing import traced

PROMPT_ID = "investigate_codebase"
# Shorter quotes, such as a closing bracket, are in every file and prove nothing.
MIN_QUOTE_CHARS = 10


def _block_text(block: str | dict[str, object]) -> str:
    """Return the text of one content block. A block without text, such as a tool call, counts as it prints."""
    if isinstance(block, dict):
        text = block.get("text")
        if isinstance(text, str):
            return text
    return str(block)


def _message_content_text(content: str | list[str | dict[str, object]]) -> str:
    """Return a message's content as text. Providers send one string or a list of blocks."""
    if isinstance(content, str):
        return content
    return "\n".join(_block_text(block) for block in content)


def _replace_tool_content(msg: ToolMessage, new_content: str) -> ToolMessage:
    """Return the tool message with other content. Its id, name and call id stay, so providers still match it."""
    copy = msg.model_copy()
    copy.content = new_content
    return copy


def _compact_messages_for_summary(
    messages: list[BaseMessage],
    *,
    max_tool_chars: int = 8_000,
    max_total_chars: int = 60_000,
) -> list[BaseMessage]:
    """Compact oversized ToolMessage payloads while preserving HumanMessage and AIMessage content."""
    compacted: list[BaseMessage] = []
    tools: list[tuple[int, ToolMessage]] = []
    lengths: list[int] = []

    for idx, msg in enumerate(messages):
        text = _message_content_text(msg.content)
        if isinstance(msg, ToolMessage):
            if len(text) > max_tool_chars:
                text = f"{text[:max_tool_chars]}\n...[compacted {len(text) - max_tool_chars} chars]"
                msg = _replace_tool_content(msg, text)
            tools.append((idx, msg))
        compacted.append(msg)
        lengths.append(len(text))

    total_chars = sum(lengths)
    if total_chars > max_total_chars:
        for idx, tool in tools:
            if total_chars <= max_total_chars:
                break
            placeholder = f"[compacted earlier {tool.name or 'tool'} output id={tool.tool_call_id or 'unknown'}]"
            if len(placeholder) < lengths[idx]:
                compacted[idx] = _replace_tool_content(tool, placeholder)
                total_chars -= lengths[idx] - len(placeholder)
                lengths[idx] = len(placeholder)

    return compacted


def _summarize(llm: BaseChatModel, messages: list[BaseMessage]) -> SuspectedCode:
    return ask(llm, SuspectedCode, _compact_messages_for_summary(messages), who="Investigate stage")


def _step_messages(step: object) -> list[BaseMessage]:
    """Return the messages of one streamed step. The agent's own types don't say that a step has any."""
    if not isinstance(step, dict):
        raise TypeError(f"The search agent streamed a {type(step).__name__}, not its state.")
    messages: object = step["messages"]
    if not isinstance(messages, list):
        raise TypeError(f"The search agent's messages are a {type(messages).__name__}, not a list.")
    checked: list[BaseMessage] = []
    for message in messages:
        if not isinstance(message, BaseMessage):
            raise TypeError(f"The search agent's messages hold a {type(message).__name__}, not a message.")
        checked.append(message)
    return checked


def _search(agent: RepoAgent, question: HumanMessage, recursion_limit: int) -> tuple[list[BaseMessage], bool]:
    """Run the search; return its messages and whether it was cut off by the step limit."""
    found: list[BaseMessage] = [question]
    try:
        for step in agent.stream(
            {"messages": [question]}, config={"recursion_limit": recursion_limit}, stream_mode="values"
        ):
            found = _step_messages(step)
    except GraphRecursionError:
        # A tool call that never got its answer is rejected by model providers.
        while found and isinstance(last := found[-1], AIMessage) and last.tool_calls:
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


def _quote_checked(root: Path, answer: SuspectedCode) -> QuoteCheckedCode:
    """Return the answer with only the places whose quote is in the file. This is the quote check."""
    checked: list[CodeQuote] = []
    for place in answer.causes:
        if _quote_problem(root, place) is not None:
            continue
        resolved = _resolve_source_file(root, place.file)
        if resolved is not None:
            checked.append(CodeQuote(file=resolved.relative_to(root).as_posix(), quote=place.quote, why=place.why))
    return QuoteCheckedCode(causes=checked, reason=answer.reason)


@traced("stage2_investigate", "chain")
def run_investigate(
    state: SharedState,
    repo_root: str | Path,
    shown: Attempt,
    opinion: FailureOpinion,
    tried: list[str],
    feature_map: str = "",
    model: BaseChatModel | None = None,
    logger: EventLogger | None = None,
    max_turns: int = 8,
    prompt_version: str | None = None,
) -> QuoteCheckedCode:
    """Find the code behind the failed step. Only places with a checked quote are returned."""
    # Set before the prompt loads, so a crash anywhere in this stage names it.
    with track_stage(state, StageName.INVESTIGATE):
        summary = state.get("summary")
        if summary is None:
            raise ValueError("Investigate stage requires state['summary'] from Stage 1.")

        root = Path(repo_root).resolve()
        run_id, stage = state["run_id"], StageName.INVESTIGATE
        recursion_limit = max(12, max_turns * 2 + 6)
        prompt = load_prompt(PROMPT_ID, version=prompt_version)
        start_step(state, stage, prompt, resolve_model_name(stage))
        arch_text, arch_path = load_architecture_doc_with_path(root)
        log_stage(logger, run_id, stage, EventType.STAGE_STARTED, {
            "repo_root": str(root), "architecture_doc_path": arch_path, **stamp_prompt_metadata(prompt),
        })

        with failure_logged(state, logger, stage):
            llm = model or get_model(StageName.INVESTIGATE)
            system_prompt = build_investigate_system_prompt(
                prompt.body, arch_doc=arch_text, arch_path=arch_path, feature_map=feature_map
            )
            agent = create_repo_agent(root, llm, system_prompt=system_prompt, read_only=True)
            question = build_investigate_user_message(summary, shown, opinion, tried, max_turns=max_turns)
            messages, cut_off = _search(agent, question, recursion_limit)
            # A search that runs out of steps still knows which files it read, so use that.
            messages = messages + [HumanMessage(content=INVESTIGATE_SUMMARIZE_INSTRUCTION)]
            answers = [_summarize(llm, messages)]
            if answers[0].causes and not _quote_checked(root, answers[0]).causes:
                problems = [f"{p.file}, quote `{p.quote}`: {_quote_problem(root, p)}." for p in answers[0].causes]
                messages += [AIMessage(content=answers[0].model_dump_json()), build_quote_problem_message(problems)]
                answers.append(_summarize(llm, messages))

        code = _quote_checked(root, answers[-1])
        log_stage(logger, run_id, stage, EventType.STAGE_COMPLETED, {
            **code.model_dump(mode="json"),
            "dropped": [p.model_dump(mode="json") for a in answers for p in a.causes if _quote_problem(root, p)],
            "cut_off": cut_off,
        })
        return code
