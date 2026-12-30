"""Unit tests for feature_map.md discovery, symlink safety, and loading."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock, patch

from deepagents import SubAgentMiddleware
from deepagents.backends import StateBackend
from deepagents.middleware.filesystem import FilesystemMiddleware
from deepagents.middleware.summarization import SummarizationMiddleware
from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import AIMessage

from src.orchestrator.repo_agent import (
    build_investigate_system_prompt,
    build_repo_permissions,
    create_repo_agent,
    find_architecture_doc,
    find_feature_map,
    load_architecture_doc_with_path,
    load_feature_map,
    load_feature_map_with_path,
)


def _write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def test_missing_feature_map_returns_empty(tmp_path: Path) -> None:
    """Missing feature map returns None / ('', None) / ''."""
    assert find_feature_map(tmp_path) is None
    assert load_feature_map_with_path(tmp_path) == ("", None)
    assert load_feature_map(tmp_path) == ""
    assert find_feature_map(tmp_path / "does_not_exist") is None


def test_root_feature_map_discovered(tmp_path: Path) -> None:
    """Root feature_map.md is found and returned with posix relative path."""
    target = _write(tmp_path / "feature_map.md", "# Root Map\n")

    assert find_feature_map(tmp_path) == target.resolve()
    assert load_feature_map_with_path(tmp_path) == ("# Root Map\n", "feature_map.md")
    assert load_feature_map(tmp_path) == "# Root Map\n"


def test_docs_feature_map_discovered(tmp_path: Path) -> None:
    """docs/feature_map.md is discovered when root file is absent."""
    target = _write(tmp_path / "docs" / "feature_map.md", "# Docs Map\n")

    assert find_feature_map(tmp_path) == target.resolve()
    assert load_feature_map_with_path(tmp_path) == ("# Docs Map\n", "docs/feature_map.md")


def test_bug_finder_feature_map_discovered(tmp_path: Path) -> None:
    """.bug-finder/feature_map.md is discovered when root and docs files are absent."""
    target = _write(tmp_path / ".bug-finder" / "feature_map.md", "# Hidden Map\n")

    assert find_feature_map(tmp_path) == target.resolve()
    assert load_feature_map_with_path(tmp_path) == ("# Hidden Map\n", ".bug-finder/feature_map.md")


def test_priority_order_when_multiple_exist(tmp_path: Path) -> None:
    """Priority is root > docs > .bug-finder > shallow recursive match."""
    nested = _write(tmp_path / "apps" / "web" / "feature_map.md", "nested")
    hidden = _write(tmp_path / ".bug-finder" / "feature_map.md", "hidden")
    docs = _write(tmp_path / "docs" / "feature_map.md", "docs")
    root = _write(tmp_path / "feature_map.md", "root")

    assert find_feature_map(tmp_path) == root.resolve()
    assert load_feature_map_with_path(tmp_path) == ("root", "feature_map.md")

    root.unlink()
    assert find_feature_map(tmp_path) == docs.resolve()
    assert load_feature_map_with_path(tmp_path) == ("docs", "docs/feature_map.md")

    docs.unlink()
    assert find_feature_map(tmp_path) == hidden.resolve()
    assert load_feature_map_with_path(tmp_path) == ("hidden", ".bug-finder/feature_map.md")

    hidden.unlink()
    assert find_feature_map(tmp_path) == nested.resolve()
    assert load_feature_map_with_path(tmp_path) == ("nested", "apps/web/feature_map.md")


def test_nested_deterministic_sort_and_depth_limit(tmp_path: Path) -> None:
    """Shallow search returns lexicographically first match within depth <= 3 and ignores depth > 3."""
    _write(tmp_path / "a" / "b" / "c" / "d" / "feature_map.md", "too deep")
    assert find_feature_map(tmp_path) is None

    depth_three = _write(tmp_path / "z" / "b" / "c" / "feature_map.md", "depth 3")
    assert find_feature_map(tmp_path) == depth_three.resolve()
    assert load_feature_map_with_path(tmp_path) == ("depth 3", "z/b/c/feature_map.md")

    web = _write(tmp_path / "apps" / "web" / "feature_map.md", "web")
    _write(tmp_path / "apps" / "z_admin" / "feature_map.md", "admin")
    assert find_feature_map(tmp_path) == web.resolve()
    assert load_feature_map_with_path(tmp_path) == ("web", "apps/web/feature_map.md")


def test_skips_ignored_directories(tmp_path: Path) -> None:
    """Ignored directories (node_modules, dist, build, .git, .venv, __pycache__) are skipped."""
    for skipped in (".git", "node_modules", "dist", "build", ".venv", "__pycache__"):
        _write(tmp_path / skipped / "feature_map.md", f"in {skipped}")
        _write(tmp_path / "apps" / skipped / "feature_map.md", f"nested {skipped}")

    assert find_feature_map(tmp_path) is None

    valid = _write(tmp_path / "packages" / "billing" / "feature_map.md", "billing")
    assert find_feature_map(tmp_path) == valid.resolve()


def test_symlinks_outside_repo_root_are_ignored(tmp_path: Path) -> None:
    """Symlinks resolving outside repo_root are rejected in both priority and recursive paths."""
    repo = tmp_path / "repo"
    repo.mkdir()
    outside = _write(tmp_path / "outside.md", "secret outside content")

    (repo / "feature_map.md").symlink_to(outside)
    (repo / "docs").mkdir()
    (repo / "docs" / "feature_map.md").symlink_to(outside)
    (repo / "apps" / "web").mkdir(parents=True)
    (repo / "apps" / "web" / "feature_map.md").symlink_to(outside)

    assert find_feature_map(repo) is None
    assert load_feature_map_with_path(repo) == ("", None)

    valid = _write(repo / "services" / "checkout" / "feature_map.md", "safe checkout map")
    assert find_feature_map(repo) == valid.resolve()
    assert load_feature_map_with_path(repo) == ("safe checkout map", "services/checkout/feature_map.md")


def test_truncation_behavior(tmp_path: Path) -> None:
    """Content exceeding max_chars is truncated with the standard suffix."""
    text = "x" * 120
    _write(tmp_path / "docs" / "feature_map.md", text)

    content, rel_path = load_feature_map_with_path(tmp_path, max_chars=50)
    assert rel_path == "docs/feature_map.md"
    assert content == ("x" * 50) + "\n...[truncated]"
    assert load_feature_map(tmp_path, max_chars=50) == content


def test_large_feature_map_not_truncated_by_default(tmp_path: Path) -> None:
    """Feature maps larger than 8,000 chars keep trailing boundary sections by default."""
    marker = "### Application Boundaries Crossed\n- POST /api/submit -> backend API\n"
    text = ("# Feature Map\n" + ("- Entry\n" * 1900) + marker)
    assert len(text) > 15_000
    assert len(text) < 40_000
    _write(tmp_path / "feature_map.md", text)

    content, rel_path = load_feature_map_with_path(tmp_path)
    assert rel_path == "feature_map.md"
    assert content == text
    assert marker in content
    assert "...[truncated]" not in content
    assert load_feature_map(tmp_path) == text


def test_architecture_doc_priority_and_symlink_safety(tmp_path: Path) -> None:
    """Priority is ARCHITECTURE.md > docs/ARCHITECTURE.md > AGENTS.md > CLAUDE.md; outside symlinks blocked."""
    repo = tmp_path / "repo"
    repo.mkdir()
    outside = _write(tmp_path / "outside_arch.md", "secret outside arch")
    (repo / "ARCHITECTURE.md").symlink_to(outside)
    assert find_architecture_doc(repo) is None
    assert load_architecture_doc_with_path(repo) == ("", None)
    (repo / "ARCHITECTURE.md").unlink()

    claude_doc = _write(repo / "CLAUDE.md", "# Claude Guide\n")
    agents_doc = _write(repo / "AGENTS.md", "# Agents Guide\n")
    docs_arch = _write(repo / "docs" / "ARCHITECTURE.md", "# Docs Arch\n")
    root_arch = _write(repo / "ARCHITECTURE.md", "# Root Arch\n")

    assert load_architecture_doc_with_path(repo) == ("# Root Arch\n", "ARCHITECTURE.md")
    root_arch.unlink()
    assert load_architecture_doc_with_path(repo) == ("# Docs Arch\n", "docs/ARCHITECTURE.md")
    docs_arch.unlink()
    assert load_architecture_doc_with_path(repo) == ("# Agents Guide\n", "AGENTS.md")
    agents_doc.unlink()
    assert load_architecture_doc_with_path(repo) == ("# Claude Guide\n", "CLAUDE.md")
    claude_doc.unlink()
    assert load_architecture_doc_with_path(repo) == ("", None)


def test_build_investigate_system_prompt_order_and_determinism() -> None:
    """Static system prompt places role -> arch_doc -> feature_map identically on every call."""
    first = build_investigate_system_prompt(
        "  Role instructions.  ",
        arch_doc="Arch content.",
        arch_path="docs/ARCHITECTURE.md",
        feature_map="Feature map content.",
    )
    second = build_investigate_system_prompt(
        "  Role instructions.  ",
        arch_doc="Arch content.",
        arch_path="docs/ARCHITECTURE.md",
        feature_map="Feature map content.",
    )
    assert first == second

    role_idx = first.index("Role instructions.")
    arch_idx = first.index("## Target Architecture & Guide (docs/ARCHITECTURE.md)\nArch content.")
    fm_idx = first.index("## Feature Map & Application Boundaries\nFeature map content.")
    assert role_idx < arch_idx < fm_idx

    no_fm = build_investigate_system_prompt("Role only.", arch_doc="Arch only.")
    assert "## Target Architecture & Guide\nArch only." in no_fm
    assert "(No feature_map.md found; start with ls, glob, or grep.)" in no_fm


def test_create_repo_agent_wires_custom_middleware_with_shared_permissions(tmp_path: Path) -> None:
    """create_repo_agent wires permissions, eviction, compaction, bounded recursion, and no subagents."""
    fake_llm = GenericFakeChatModel(messages=iter([AIMessage(content="ok")]))
    mock_graph = MagicMock()
    mock_graph.with_config.return_value = "configured-mock-graph"
    with patch("src.orchestrator.repo_agent.create_agent", return_value=mock_graph) as mock_create:
        result = create_repo_agent(
            tmp_path,
            fake_llm,
            system_prompt="Static prompt.",
            read_only=True,
            tool_token_limit_before_evict=2500,
            summary_trigger_tokens=18_000,
            summary_keep_messages=4,
        )

    assert result == "configured-mock-graph"
    kwargs = mock_create.call_args.kwargs
    middleware = kwargs["middleware"]

    fs_mw = next(m for m in middleware if isinstance(m, FilesystemMiddleware))
    sum_mw = next(m for m in middleware if isinstance(m, SummarizationMiddleware))

    assert not any(isinstance(m, SubAgentMiddleware) for m in middleware)
    assert fs_mw._permissions == build_repo_permissions(read_only=True)
    assert fs_mw._tool_token_limit_before_evict == 2500
    assert "execute" not in [t.name for t in fs_mw.tools]
    assert isinstance(sum_mw._backend, StateBackend)
    assert sum_mw._lc_helper.trigger == ("tokens", 18_000)
    assert sum_mw._lc_helper.keep == ("messages", 4)
    mock_graph.with_config.assert_called_once_with({"recursion_limit": 22})


def test_create_repo_agent_attaches_anthropic_caching_only_for_anthropic(tmp_path: Path) -> None:
    """Anthropic prompt caching is attached for Anthropic models and omitted for others."""
    from langchain_anthropic.middleware import AnthropicPromptCachingMiddleware

    fake_llm = GenericFakeChatModel(messages=iter([AIMessage(content="ok")]))
    mock_graph = MagicMock()
    mock_graph.with_config.return_value = "configured"

    with patch("src.orchestrator.repo_agent.create_agent", return_value=mock_graph) as mock_create:
        create_repo_agent(tmp_path, fake_llm, system_prompt="Static prompt.")
    non_anthropic_mw = mock_create.call_args.kwargs["middleware"]
    assert not any(isinstance(m, AnthropicPromptCachingMiddleware) for m in non_anthropic_mw)

    with patch("src.orchestrator.repo_agent.create_agent", return_value=mock_graph) as mock_create:
        create_repo_agent(tmp_path, "anthropic:claude-haiku-5-5", system_prompt="Static prompt.")
    anthropic_mw = mock_create.call_args.kwargs["middleware"]
    assert any(isinstance(m, AnthropicPromptCachingMiddleware) for m in anthropic_mw)
