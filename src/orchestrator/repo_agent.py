"""Pure Deep Agents filesystem backend and permission policy helpers."""

from __future__ import annotations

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
    fm_path = repo_root.resolve() / "feature_map.md"
    if not fm_path.is_file():
        return ""
    text = fm_path.read_text(encoding="utf-8", errors="replace")
    return text[:max_chars] + ("\n...[truncated]" if len(text) > max_chars else "")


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
