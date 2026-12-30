"""Keep the guide for coding agents short, linked and in one place."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).parents[1]


def test_current_docs_pass_the_docs_check() -> None:
    script = ROOT / ".agents/skills/verify-docs-sync/scripts/check_docs.py"
    done = subprocess.run([sys.executable, str(script), "--repo-root", str(ROOT)], capture_output=True, text=True, check=False)
    assert done.returncode == 0, done.stdout


def test_every_agent_reads_the_same_short_guide() -> None:
    guide = (ROOT / "AGENTS.md").read_text(encoding="utf-8")
    assert (ROOT / "CLAUDE.md").read_text(encoding="utf-8").strip() == "@AGENTS.md"
    assert "(docs/product.md)" in guide and "(docs/loyal-copies.md)" in guide
    assert len(guide.splitlines()) <= 100, "Move detail to docs/ and link to it. A long guide goes unread."
