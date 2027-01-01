"""Pure Deep Agents filesystem backend and permission policy helpers."""

from __future__ import annotations

import os
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, Protocol

from deepagents import DeepAgentState, FilesystemPermission, FsToolName
from deepagents.backends import FilesystemBackend, StateBackend
from deepagents.backends.utils import validate_path
from deepagents.middleware.filesystem import FilesystemMiddleware
from deepagents.middleware.patch_tool_calls import PatchToolCallsMiddleware
from deepagents.middleware.summarization import SummarizationMiddleware
from deepagents.middleware.unsupported_content import UnsupportedContentMiddleware
from langchain.agents import create_agent
from langchain.agents.middleware import AgentMiddleware, ModelRefusalMiddleware
from langchain_core.language_models import BaseChatModel
from langchain_core.runnables import RunnableConfig
import wcmatch.glob as wcglob

if TYPE_CHECKING:
    from langchain.agents.middleware import InputAgentState
    from langchain_anthropic.middleware import AnthropicPromptCachingMiddleware

DEFAULT_RECURSION_LIMIT = 22
_REPO_FS_TOOLS: list[FsToolName] = [
    "ls",
    "read_file",
    "write_file",
    "edit_file",
    "delete",
    "glob",
    "grep",
]

DENIED_PATHS = [
    "/.env", "/**/.env", "/.env.*", "/**/.env.*",
    "/.dev.vars", "/**/.dev.vars",
    "/node_modules/**", "/**/node_modules/**",
    "/.git/**", "/**/.git/**",
]
_DENIED_PATH_FLAGS: int = wcglob.GLOBSTAR | wcglob.DOTGLOB | wcglob.BRACE


def _is_denied_repo_path(virtual_path: str) -> bool:
    """Return True when virtual_path matches any DENIED_PATHS rule using Deep Agents glob flags."""
    return any(wcglob.globmatch(virtual_path, pattern, flags=_DENIED_PATH_FLAGS) for pattern in DENIED_PATHS)


def resolve_repo_file(root: Path, file_path: str) -> Path | None:
    """Return resolved regular file inside root if neither requested nor target path matches DENIED_PATHS."""
    try:
        requested = "/" + validate_path(file_path).lstrip("/")
        if _is_denied_repo_path(requested):
            return None
        resolved_root = root.resolve()
        resolved = (resolved_root / requested.lstrip("/")).resolve()
        if not resolved.is_relative_to(resolved_root) or not resolved.is_file():
            return None
        target_virtual = f"/{resolved.relative_to(resolved_root).as_posix()}"
        if _is_denied_repo_path(target_virtual):
            return None
    except (OSError, ValueError, RuntimeError):
        return None
    return resolved

_FEATURE_MAP_CANDIDATES = (
    Path("feature_map.md"),
    Path("docs") / "feature_map.md",
    Path(".bug-finder") / "feature_map.md",
)
_ARCH_DOC_CANDIDATES = (
    Path("ARCHITECTURE.md"),
    Path("docs") / "ARCHITECTURE.md",
    Path("AGENTS.md"),
    Path("CLAUDE.md"),
)
_FEATURE_MAP_SKIP_DIRS = frozenset({".git", "node_modules", "dist", "build", ".venv", "__pycache__"})
_FEATURE_MAP_MAX_DEPTH = 3


def _resolve_feature_map_candidate(candidate: Path, root: Path) -> Path | None:
    """Return resolved candidate path if it is a regular file strictly inside root."""
    try:
        resolved = candidate.resolve(strict=True)
    except OSError:
        return None
    if not resolved.is_relative_to(root) or not resolved.is_file():
        return None
    return resolved


def find_feature_map(repo_root: Path) -> Path | None:
    """Locate feature_map.md in repo_root following deterministic priority rules."""
    root = repo_root.resolve()
    if not root.is_dir():
        return None

    for rel_candidate in _FEATURE_MAP_CANDIDATES:
        resolved = _resolve_feature_map_candidate(root / rel_candidate, root)
        if resolved is not None:
            return resolved

    matches: list[tuple[str, Path]] = []
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        current = Path(dirpath)
        rel_dir = current.relative_to(root)
        depth = len(rel_dir.parts)
        if depth > _FEATURE_MAP_MAX_DEPTH:
            dirnames[:] = []
            continue
        if depth == _FEATURE_MAP_MAX_DEPTH:
            dirnames[:] = []
        else:
            dirnames[:] = sorted(d for d in dirnames if d not in _FEATURE_MAP_SKIP_DIRS)

        if "feature_map.md" in filenames:
            candidate = current / "feature_map.md"
            resolved = _resolve_feature_map_candidate(candidate, root)
            if resolved is not None:
                matches.append((candidate.relative_to(root).as_posix(), resolved))

    if not matches:
        return None
    matches.sort(key=lambda item: item[0])
    return matches[0][1]


def find_architecture_doc(repo_root: Path) -> Path | None:
    """Locate target architecture or agent guide docs in deterministic priority order."""
    root = repo_root.resolve()
    if not root.is_dir():
        return None
    for rel_candidate in _ARCH_DOC_CANDIDATES:
        resolved = _resolve_feature_map_candidate(root / rel_candidate, root)
        if resolved is not None:
            return resolved
    return None


def load_architecture_doc_with_path(
    repo_root: Path,
    max_chars: int = 12_000,
) -> tuple[str, str | None]:
    """Return (contents, relative_posix_path) for the first architecture doc found, else ('', None)."""
    root = repo_root.resolve()
    doc_path = find_architecture_doc(root)
    if doc_path is None:
        return "", None
    text = doc_path.read_text(encoding="utf-8", errors="replace")
    content = text[:max_chars] + ("\n...[truncated]" if len(text) > max_chars else "")
    return content, doc_path.relative_to(root).as_posix()


def load_feature_map_with_path(repo_root: Path, max_chars: int = 40_000) -> tuple[str, str | None]:
    """Return (contents, relative_posix_path) when a feature map is found, else ('', None)."""
    root = repo_root.resolve()
    fm_path = find_feature_map(root)
    if fm_path is None:
        return "", None
    text = fm_path.read_text(encoding="utf-8", errors="replace")
    content = text[:max_chars] + ("\n...[truncated]" if len(text) > max_chars else "")
    return content, fm_path.relative_to(root).as_posix()


def build_investigate_system_prompt(
    role_prompt: str,
    *,
    arch_doc: str = "",
    arch_path: str | None = None,
    feature_map: str = "",
) -> str:
    """Assemble a byte-stable static system prefix: role -> architecture doc -> feature map."""
    sections = [role_prompt.strip()]
    if arch_doc:
        arch_header = (
            f"## Target Architecture & Guide ({arch_path})"
            if arch_path
            else "## Target Architecture & Guide"
        )
        sections.append(f"{arch_header}\n{arch_doc}")
    if feature_map:
        sections.append(f"## Feature Map & Application Boundaries\n{feature_map}")
    else:
        sections.append(
            "## Feature Map & Application Boundaries\n"
            "(No feature_map.md found; start with ls, glob, or grep.)"
        )
    return "\n\n".join(sections)


def build_repo_permissions(*, read_only: bool = True) -> list[FilesystemPermission]:
    """Build first-match-wins permission rules blocking secrets and junk dirs."""
    rules = [FilesystemPermission(operations=["read", "write"], paths=DENIED_PATHS, mode="deny")]
    if read_only:
        rules.append(FilesystemPermission(operations=["write"], paths=["/**"], mode="deny"))
        rules.append(FilesystemPermission(operations=["read"], paths=["/**"], mode="allow"))
    else:
        rules.append(FilesystemPermission(operations=["read", "write"], paths=["/**"], mode="allow"))
    return rules


def load_feature_map(repo_root: Path, max_chars: int = 40_000) -> str:
    """Return feature_map.md contents when present, or an empty string."""
    content, _ = load_feature_map_with_path(repo_root, max_chars=max_chars)
    return content


def _anthropic_prompt_caching_middleware(llm: str | BaseChatModel) -> AnthropicPromptCachingMiddleware | None:
    """Attach Anthropic prompt caching only when llm is an Anthropic chat model."""
    if isinstance(llm, str):
        if not llm.startswith("anthropic:"):
            return None
    else:
        # A model can only be Anthropic's when its package is loaded, so other providers never import it.
        if sys.modules.get("langchain_anthropic") is None:
            return None
        from langchain_anthropic import ChatAnthropic

        if not isinstance(llm, ChatAnthropic):
            return None
    from langchain_anthropic.middleware import AnthropicPromptCachingMiddleware

    return AnthropicPromptCachingMiddleware(unsupported_model_behavior="ignore")


class RepoAgent(Protocol):
    """What the code search uses of the agent: one stream that gives the whole state after each step.

    LangGraph types a streamed step as `Any`, and its shape depends on the stream mode. Here the mode
    is fixed to the one that gives the whole state, and a step is an `object`, so the reader must
    check it before use.
    """

    def stream(
        self, input: InputAgentState, config: RunnableConfig | None = None, *, stream_mode: Literal["values"]
    ) -> Iterator[object]: ...


def create_repo_agent(
    repo_root: Path,
    llm: str | BaseChatModel,
    *,
    system_prompt: str,
    read_only: bool = True,
    tool_token_limit_before_evict: int = 4000,
    summary_trigger_tokens: int = 40_000,
    summary_keep_messages: int = 6,
    recursion_limit: int = DEFAULT_RECURSION_LIMIT,
) -> RepoAgent:
    """Create a single-agent repo inspector with virtual_mode, permissions, compaction, and no subagents."""
    backend = FilesystemBackend(root_dir=repo_root.resolve(), virtual_mode=True)
    perms = build_repo_permissions(read_only=read_only)
    fs_middleware = FilesystemMiddleware(
        backend=backend,
        permissions=perms,
        tool_token_limit_before_evict=tool_token_limit_before_evict,
        tools=list(_REPO_FS_TOOLS),
    )
    summary_middleware = SummarizationMiddleware(
        model=llm,
        backend=StateBackend(),
        trigger=("tokens", summary_trigger_tokens),
        keep=("messages", summary_keep_messages),
    )
    # Each middleware names its own state type, and LangChain gives a list of them no common type but this one.
    middleware: list[AgentMiddleware[Any, Any, Any]] = [  # type: ignore[explicit-any]
        fs_middleware,
        summary_middleware,
        PatchToolCallsMiddleware(),
    ]
    caching_middleware = _anthropic_prompt_caching_middleware(llm)
    if caching_middleware is not None:
        middleware.append(caching_middleware)
    middleware.extend([UnsupportedContentMiddleware(), ModelRefusalMiddleware()])
    return create_agent(
        llm,
        system_prompt=system_prompt,
        middleware=middleware,
        state_schema=DeepAgentState,
    ).with_config({"recursion_limit": recursion_limit})
