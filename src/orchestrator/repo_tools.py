"""Deep Agents filesystem backend, permission policy, and Step A repo search."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from deepagents import FilesystemPermission, create_deep_agent
from deepagents.backends import FilesystemBackend
from langchain_core.messages import HumanMessage

from src.orchestrator.schemas import BugIntent
from src.orchestrator.stage2_prompts import STEP_A_SYSTEM, build_step_a_messages
from src.orchestrator.stage2_schemas import InvestigationSummary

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
    read_only: bool = True,
    system_prompt: str = STEP_A_SYSTEM,
) -> Any:
    """Create a Deep Agent scoped to repo_root with virtual_mode and permission rules."""
    backend = FilesystemBackend(root_dir=repo_root.resolve(), virtual_mode=True)
    return create_deep_agent(
        model=llm,
        backend=backend,
        permissions=build_repo_permissions(read_only=read_only),
        system_prompt=system_prompt,
    )


def find_guilty_files(intent: BugIntent, repo_root: Path, llm: Any, max_turns: int = 6) -> InvestigationSummary:
    """Step A: read-only Deep Agent search starting from feature_map.md."""
    agent = create_repo_agent(repo_root, llm, read_only=True, system_prompt=STEP_A_SYSTEM)
    _, user_msg = build_step_a_messages(intent, load_feature_map(repo_root))
    result = agent.invoke(
        {"messages": [user_msg]},
        config={"recursion_limit": max(12, max_turns * 4)},
    )
    summary = llm.with_structured_output(InvestigationSummary).invoke(
        result["messages"] + [HumanMessage(content="Summarize your findings as InvestigationSummary.")]
    )
    if summary is None:
        raise RuntimeError("Stage 2 Step A returned no structured InvestigationSummary.")
    return summary
