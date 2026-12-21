"""Pure Deep Agents filesystem backend and permission policy helpers."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from deepagents import FilesystemPermission, create_deep_agent
from deepagents.backends import FilesystemBackend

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


def load_feature_map_with_path(repo_root: Path, max_chars: int = 8000) -> tuple[str, str | None]:
    """Return (contents, relative_posix_path) when a feature map is found, else ('', None)."""
    root = repo_root.resolve()
    fm_path = find_feature_map(root)
    if fm_path is None:
        return "", None
    text = fm_path.read_text(encoding="utf-8", errors="replace")
    content = text[:max_chars] + ("\n...[truncated]" if len(text) > max_chars else "")
    return content, fm_path.relative_to(root).as_posix()


def build_repo_permissions(*, read_only: bool = True) -> list[FilesystemPermission]:
    """Build first-match-wins permission rules blocking secrets and junk dirs."""
    rules = [FilesystemPermission(operations=["read", "write"], paths=DENIED_PATHS, mode="deny")]
    if read_only:
        rules.append(FilesystemPermission(operations=["write"], paths=["/**"], mode="deny"))
        rules.append(FilesystemPermission(operations=["read"], paths=["/**"], mode="allow"))
    else:
        rules.append(FilesystemPermission(operations=["read", "write"], paths=["/**"], mode="allow"))
    return rules


def load_feature_map(repo_root: Path, max_chars: int = 8000) -> str:
    """Return feature_map.md contents when present, or an empty string."""
    content, _ = load_feature_map_with_path(repo_root, max_chars=max_chars)
    return content


def create_repo_agent(
    repo_root: Path,
    llm: Any,
    *,
    system_prompt: str,
    read_only: bool = True,
) -> Any:
    """Create a Deep Agent scoped to repo_root with virtual_mode and permission rules."""
    backend = FilesystemBackend(root_dir=repo_root.resolve(), virtual_mode=True)
    return create_deep_agent(
        model=llm,
        backend=backend,
        permissions=build_repo_permissions(read_only=read_only),
        system_prompt=system_prompt,
    )
