"""Immutable Markdown prompt registry, content hashing, diffing, and trace stamping."""

from __future__ import annotations

import difflib
import hashlib
import json
import re
from pathlib import Path

from langsmith.run_helpers import get_current_run_tree
from pydantic import BaseModel, ConfigDict

PROMPTS_DIR = Path(__file__).resolve().parent / "prompts"
REQUIRED_KEYS = ("id", "stage", "version", "domain", "output_schema", "responsibility")


class PromptSpec(BaseModel):
    """Immutable loaded prompt specification with version and content fingerprint."""

    model_config = ConfigDict(frozen=True)

    id: str
    stage: str
    version: str
    domain: str
    output_schema: str
    responsibility: str
    content_hash: str
    body: str
    path: str

    @property
    def ref(self) -> str:
        return f"{self.id}@{self.version}+{self.content_hash}"

    @property
    def metadata(self) -> dict[str, str]:
        return {"prompt_id": self.id, "prompt_version": self.version, "prompt_hash": self.content_hash}


def _version_sort_key(version: str) -> tuple[int, str]:
    match = re.fullmatch(r"v(\d+)", version)
    return (int(match.group(1)), version) if match else (10**9, version)


def _parse_frontmatter(raw: str, path: Path) -> tuple[dict[str, str], str]:
    lines = raw.splitlines()
    if len(lines) < 3 or lines[0].strip() != "---":
        raise ValueError(f"Prompt file missing YAML frontmatter start '---': {path}")
    try:
        end_idx = lines.index("---", 1)
    except ValueError as exc:
        raise ValueError(f"Prompt file missing closing YAML frontmatter '---': {path}") from exc

    meta: dict[str, str] = {}
    for line in lines[1:end_idx]:
        if not line.strip():
            continue
        if ":" not in line:
            raise ValueError(f"Invalid frontmatter line {line!r} in {path}")
        key, value = line.split(":", 1)
        meta[key.strip()] = value.strip().strip("\"'")

    missing = [k for k in REQUIRED_KEYS if not meta.get(k)]
    if missing:
        raise ValueError(f"Prompt {path} missing required frontmatter keys: {', '.join(missing)}")
    body = "\n".join(lines[end_idx + 1 :]).strip()
    if not body:
        raise ValueError(f"Prompt {path} has an empty body.")
    return meta, body


def _read_manifest(prompts_dir: Path) -> object:
    return json.loads((prompts_dir / "manifest.json").read_text(encoding="utf-8"))


def _manifest_entries(found: object, prompts_dir: Path) -> dict[str, object]:
    if not isinstance(found, dict):
        raise ValueError(
            f"{prompts_dir / 'manifest.json'} must hold a JSON object that maps each prompt ID to its active version."
        )
    return found


def _text_version(prompt_id: str, version: object, prompts_dir: Path) -> str:
    if not isinstance(version, str):
        raise ValueError(
            f"{prompts_dir / 'manifest.json'}: the active version of {prompt_id!r} must be text such as \"v1\"."
        )
    return version


def load_manifest(prompts_dir: Path = PROMPTS_DIR) -> dict[str, str]:
    """Load active prompt version pointers from manifest.json.

    Raises ValueError when the file is not a JSON object that maps each prompt ID to a version in text.
    """
    entries = _manifest_entries(_read_manifest(prompts_dir), prompts_dir)
    return {prompt_id: _text_version(prompt_id, version, prompts_dir) for prompt_id, version in entries.items()}


def list_prompts(prompts_dir: Path = PROMPTS_DIR) -> dict[str, list[str]]:
    """Return all prompt IDs mapped to their sorted immutable versions."""
    result: dict[str, list[str]] = {}
    for entry in sorted(prompts_dir.iterdir()):
        if entry.is_dir() and not entry.name.startswith("."):
            versions = sorted((p.stem for p in entry.glob("*.md")), key=_version_sort_key)
            if versions:
                result[entry.name] = versions
    return result


def load_prompt(
    prompt_id: str, version: str | None = None, prompts_dir: Path = PROMPTS_DIR
) -> PromptSpec:
    """Load and validate an immutable prompt file (defaults to manifest active version)."""
    # The manifest is read even when a version is given, as it always was: without a manifest that
    # parses, no prompt loads. Its shape is checked only for the one entry that a load takes from it.
    found = _read_manifest(prompts_dir)
    if version is None:
        entries = _manifest_entries(found, prompts_dir)
        if prompt_id not in entries:
            raise KeyError(f"Prompt {prompt_id!r} not found in manifest.json")
        version = _text_version(prompt_id, entries[prompt_id], prompts_dir)

    path = prompts_dir / prompt_id / f"{version}.md"
    if not path.is_file():
        raise FileNotFoundError(f"Prompt file not found: {path}")

    meta, body = _parse_frontmatter(path.read_text(encoding="utf-8"), path)
    if meta["id"] != prompt_id or meta["version"] != version:
        raise ValueError(
            f"Prompt metadata mismatch in {path}: expected {prompt_id}@{version}, "
            f"got {meta['id']}@{meta['version']}"
        )
    content_hash = hashlib.sha256(body.encode("utf-8")).hexdigest()[:8]
    return PromptSpec(
        id=meta["id"],
        stage=meta["stage"],
        version=meta["version"],
        domain=meta["domain"],
        output_schema=meta["output_schema"],
        responsibility=meta["responsibility"],
        content_hash=content_hash,
        body=body,
        path=str(path),
    )


def diff_prompts(
    prompt_id: str,
    from_version: str,
    to_version: str,
    *,
    include_frontmatter: bool = False,
    prompts_dir: Path = PROMPTS_DIR,
) -> str:
    """Return a unified diff comparing two immutable versions of a prompt."""
    left = load_prompt(prompt_id, from_version, prompts_dir=prompts_dir)
    right = load_prompt(prompt_id, to_version, prompts_dir=prompts_dir)
    left_text = Path(left.path).read_text(encoding="utf-8") if include_frontmatter else left.body
    right_text = Path(right.path).read_text(encoding="utf-8") if include_frontmatter else right.body
    lines = difflib.unified_diff(
        left_text.splitlines(),
        right_text.splitlines(),
        fromfile=f"{left.id}/{left.version}.md ({left.content_hash})",
        tofile=f"{right.id}/{right.version}.md ({right.content_hash})",
        lineterm="",
    )
    return "\n".join(lines)


def stamp_prompt_metadata(prompt: PromptSpec) -> dict[str, str]:
    """Attach prompt version metadata to the active LangSmith trace and return it for logging."""
    meta = prompt.metadata
    run_tree = get_current_run_tree()
    if run_tree is not None:
        run_tree.metadata.update(meta)
    return meta
