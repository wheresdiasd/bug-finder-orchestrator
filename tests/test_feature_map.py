"""Unit tests for feature_map.md discovery, symlink safety, and loading."""

from __future__ import annotations

from pathlib import Path

from src.orchestrator.repo_agent import (
    find_feature_map,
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
