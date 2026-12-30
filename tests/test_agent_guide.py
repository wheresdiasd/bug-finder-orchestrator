"""Keep the guidance for AI agents short, linked and in force."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).parents[1]
CHECK = "Fidelity & Boundary Check"


def _read(path: str) -> str:
    return (ROOT / path).read_text(encoding="utf-8")


def test_current_docs_pass_the_docs_check() -> None:
    script = ROOT / ".agents/skills/verify-docs-sync/scripts/check_docs.py"
    done = subprocess.run([sys.executable, str(script), "--repo-root", str(ROOT)], capture_output=True, text=True, check=False)
    assert done.returncode == 0, done.stdout


def test_every_agent_gets_the_same_guide() -> None:
    assert _read("CLAUDE.md").strip() == "@AGENTS.md"


def test_agent_guide_stays_a_map() -> None:
    """A long guide goes unread. Move detail to docs/ and link to it."""
    guide = _read("AGENTS.md")
    assert len(guide.splitlines()) <= 100
    assert "(docs/product.md)" in guide and "(docs/fidelity-check.md)" in guide


@pytest.mark.parametrize("path", ["AGENTS.md", "docs/product.md", "docs/fidelity-check.md", ".github/PULL_REQUEST_TEMPLATE.md"])
def test_the_check_is_asked_for_everywhere_it_is_needed(path: str) -> None:
    text = _read(path)
    assert CHECK in text
    if path != "AGENTS.md":
        for part in ("Runtime dependencies", "Loyalty verification", "Modularity check"):
            assert part in text
