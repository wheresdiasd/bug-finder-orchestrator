"""Unit tests for the immutable prompt registry, validation, diffing, and CLI toolkit."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from src.orchestrator.prompt_cli import _Args, build_parser
from src.orchestrator.prompt_cli import main as prompt_cli_main
from src.orchestrator.prompt_registry import (
    diff_prompts,
    list_prompts,
    load_manifest,
    load_prompt,
)
from src.orchestrator.schemas import StageName

REQUIRED_SECTIONS = (
    "# Role & Domain",
    "# Responsibility",
    "# Boundaries",
    "# Rules",
    "# Output Contract",
)


def test_all_registered_prompts_load_with_valid_schema_and_sections() -> None:
    """Every prompt in manifest.json resolves to a valid, well-structured immutable .md file."""
    manifest = load_manifest()
    available = list_prompts()
    valid_stages = {s.value for s in StageName}

    assert set(manifest.keys()) == {
        "extract_bug_intent",
        "investigate_codebase",
        "plan_page_steps",
        "classify_bug_diagnosis",
    }
    for prompt_id, active_version in manifest.items():
        assert active_version in available[prompt_id]
        spec = load_prompt(prompt_id)
        assert spec.id == prompt_id
        assert spec.version == active_version
        assert spec.stage in valid_stages
        assert len(spec.content_hash) == 8
        assert spec.ref == f"{prompt_id}@{active_version}+{spec.content_hash}"
        for section in REQUIRED_SECTIONS:
            assert section in spec.body, f"{prompt_id}@{active_version} missing section {section}"


def test_prompt_diff_and_cli_compare_immutable_versions(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Immutable v1/v2 prompts produce deterministic hashes and clean unified diffs via CLI."""
    (tmp_path / "manifest.json").write_text(json.dumps({"sample_prompt": "v1"}), encoding="utf-8")
    pdir = tmp_path / "sample_prompt"
    pdir.mkdir()
    template = (
        "---\n"
        "id: sample_prompt\n"
        "stage: extract_intent\n"
        "version: {version}\n"
        "domain: bug_intake\n"
        "output_schema: ReportSummary\n"
        "responsibility: Sample prompt.\n"
        "---\n\n"
        "# Role & Domain\n{role}\n"
    )
    (pdir / "v1.md").write_text(template.format(version="v1", role="Original role."), encoding="utf-8")
    (pdir / "v2.md").write_text(template.format(version="v2", role="Sharper domain role."), encoding="utf-8")

    v1 = load_prompt("sample_prompt", prompts_dir=tmp_path)
    v2 = load_prompt("sample_prompt", version="v2", prompts_dir=tmp_path)
    assert v1.version == "v1"
    assert v2.version == "v2"
    assert v1.content_hash != v2.content_hash

    diff_text = diff_prompts("sample_prompt", "v1", "v2", prompts_dir=tmp_path)
    assert "-Original role." in diff_text
    assert "+Sharper domain role." in diff_text

    assert prompt_cli_main(["--prompts-dir", str(tmp_path), "list"]) == 0
    list_out = capsys.readouterr().out
    assert "sample_prompt" in list_out and "active=v1" in list_out and "versions=v1,v2" in list_out

    assert prompt_cli_main(["--prompts-dir", str(tmp_path), "show", "sample_prompt", "--version", "v2"]) == 0
    show_out = capsys.readouterr().out
    assert f"sample_prompt@v2+{v2.content_hash}" in show_out
    assert "Sharper domain role." in show_out

    assert prompt_cli_main(["--prompts-dir", str(tmp_path), "diff", "sample_prompt", "v1", "v2"]) == 0
    diff_out = capsys.readouterr().out
    assert "-Original role." in diff_out and "+Sharper domain role." in diff_out


def test_prompt_loader_rejects_missing_or_mismatched_metadata(tmp_path: Path) -> None:
    """Loader raises clear errors on unknown IDs, missing files, or frontmatter version drift."""
    (tmp_path / "manifest.json").write_text(json.dumps({"bad_prompt": "v1"}), encoding="utf-8")
    pdir = tmp_path / "bad_prompt"
    pdir.mkdir()
    (pdir / "v1.md").write_text(
        "---\nid: bad_prompt\nstage: extract_intent\nversion: v2\n"
        "domain: x\noutput_schema: ReportSummary\nresponsibility: x\n---\n\nBody\n",
        encoding="utf-8",
    )

    with pytest.raises(KeyError, match="not found in manifest"):
        load_prompt("unknown_prompt", prompts_dir=tmp_path)

    with pytest.raises(FileNotFoundError):
        load_prompt("bad_prompt", version="v99", prompts_dir=tmp_path)

    with pytest.raises(ValueError, match="metadata mismatch"):
        load_prompt("bad_prompt", version="v1", prompts_dir=tmp_path)


def _prompt_folder(folder: Path, manifest: str) -> Path:
    """Write a manifest and one sound prompt, sample_prompt@v1."""
    (folder / "manifest.json").write_text(manifest, encoding="utf-8")
    header = "".join(f"{key}: x\n" for key in ("stage", "domain", "output_schema", "responsibility"))
    (folder / "sample_prompt").mkdir()
    (folder / "sample_prompt" / "v1.md").write_text(
        f"---\nid: sample_prompt\nversion: v1\n{header}---\nBody.\n", encoding="utf-8"
    )
    return folder


@pytest.mark.parametrize("name", ["body", "path", "content_hash"])
def test_a_header_line_named_as_a_field_the_loader_sets_is_refused(tmp_path: Path, name: str) -> None:
    """The loader sets these three fields itself, so a header line with one of their names would have no effect."""
    file = _prompt_folder(tmp_path, '{"sample_prompt": "v1"}') / "sample_prompt" / "v1.md"
    assert load_prompt("sample_prompt", prompts_dir=tmp_path).body == "Body."
    file.write_text(file.read_text(encoding="utf-8").replace("id: sample_prompt\n", f"id: sample_prompt\n{name}: x\n"), encoding="utf-8")
    with pytest.raises(ValueError, match=rf"v1\.md has a frontmatter line named '{name}'"):
        load_prompt("sample_prompt", prompts_dir=tmp_path)
    file.write_text(file.read_text(encoding="utf-8").replace(f"{name}: x\n", "note: x\n"), encoding="utf-8")
    assert load_prompt("sample_prompt", prompts_dir=tmp_path).body == "Body."


@pytest.mark.parametrize(
    ("manifest", "problem"),
    [
        ('["sample_prompt"]', "must hold a JSON object"),
        ('"sample_prompt"', "must hold a JSON object"),
        ('{"sample_prompt": 1}', "the active version of 'sample_prompt' must be text"),
        ('{"sample_prompt": null}', "the active version of 'sample_prompt' must be text"),
    ],
)
def test_a_manifest_of_the_wrong_shape_is_refused_by_name(tmp_path: Path, manifest: str, problem: str) -> None:
    """A version that is not text must not travel on and fail later as a missing file named `1.md`."""
    folder = _prompt_folder(tmp_path, manifest)
    for call in (
        lambda: load_prompt("sample_prompt", prompts_dir=folder),
        lambda: prompt_cli_main(["--prompts-dir", str(folder), "list"]),
    ):
        with pytest.raises(ValueError, match=problem) as refused:
            call()
        assert "manifest.json" in str(refused.value)
    assert load_prompt("sample_prompt", version="v1", prompts_dir=folder).body == "Body."


def test_a_broken_manifest_entry_does_not_stop_the_other_prompts(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    folder = _prompt_folder(tmp_path, '{"sample_prompt": "v1", "has_no_folder": 2}')
    assert load_prompt("sample_prompt", prompts_dir=folder).version == "v1"
    assert prompt_cli_main(["--prompts-dir", str(folder), "list"]) == 0
    assert "active=v1" in capsys.readouterr().out


def test_the_prompt_commands_store_exactly_the_arguments_they_declare() -> None:
    """argparse has no types, so `_Args` states them. A renamed option must not leave an old name there."""
    stored: set[str] = set()
    for argv in (["list"], ["show", "p"], ["diff", "p", "v1", "v2"]):
        stored |= vars(build_parser().parse_args(argv, namespace=_Args())).keys()
    assert stored == set(_Args.__annotations__)
