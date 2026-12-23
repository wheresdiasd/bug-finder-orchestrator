"""Pure Deep Agents filesystem backend and permission policy helpers."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from deepagents import FilesystemPermission, create_deep_agent
from deepagents.backends import FilesystemBackend, StateBackend
from deepagents.middleware.filesystem import FilesystemMiddleware
from deepagents.middleware.summarization import SummarizationMiddleware

DENIED_PATHS = [
    "/.env", "/**/.env", "/.env.*", "/**/.env.*",
    "/.dev.vars", "/**/.dev.vars",
    "/node_modules/**", "/**/node_modules/**",
    "/.git/**", "/**/.git/**",
]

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
    feature_map_path: str | None = None,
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
        fm_header = (
            f"## Feature Map & Application Boundaries ({feature_map_path})"
            if feature_map_path
            else "## Feature Map & Application Boundaries"
        )
        sections.append(f"{fm_header}\n{feature_map}")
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


def create_repo_agent(
    repo_root: Path,
    llm: Any,
    *,
    system_prompt: str,
    read_only: bool = True,
    tool_token_limit_before_evict: int = 4000,
    summary_trigger_tokens: int = 40_000,
    summary_keep_messages: int = 6,
) -> Any:
    """Create a Deep Agent scoped to repo_root with virtual_mode, permissions, and compaction."""
    backend = FilesystemBackend(root_dir=repo_root.resolve(), virtual_mode=True)
    perms = build_repo_permissions(read_only=read_only)
    fs_middleware = FilesystemMiddleware(
        backend=backend,
        permissions=perms,
        tool_token_limit_before_evict=tool_token_limit_before_evict,
    )
    summary_middleware = SummarizationMiddleware(
        model=llm,
        backend=StateBackend(),
        trigger=("tokens", summary_trigger_tokens),
        keep=("messages", summary_keep_messages),
    )
    return create_deep_agent(
        model=llm,
        backend=backend,
        permissions=perms,
        system_prompt=system_prompt,
        middleware=[fs_middleware, summary_middleware],
    )
