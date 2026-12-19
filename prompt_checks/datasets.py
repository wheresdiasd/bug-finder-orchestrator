"""Synthetic deterministic contract-check dataset loader and LangSmith sync."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field

DATASETS_DIR = Path(__file__).resolve().parent / "datasets"
SUPPORTED_PROMPTS = (
    "extract_bug_intent",
    "investigate_codebase",
    "generate_repro_script",
    "classify_bug_diagnosis",
)


class CheckCase(BaseModel):
    """Single synthetic contract-check case loaded from a prompt JSONL dataset."""

    id: str
    inputs: dict[str, Any]
    expected: dict[str, Any]
    tags: list[str] = Field(default_factory=list)


def load_dataset(
    prompt_id: str,
    datasets_dir: Path = DATASETS_DIR,
    limit: int | None = None,
) -> list[CheckCase]:
    """Load and validate CheckCase rows from `<datasets_dir>/<prompt_id>.jsonl`."""
    if prompt_id not in SUPPORTED_PROMPTS:
        supported = ", ".join(SUPPORTED_PROMPTS)
        raise ValueError(f"Unsupported prompt_id {prompt_id!r}; expected one of: {supported}")

    path = Path(datasets_dir) / f"{prompt_id}.jsonl"
    cases = [
        CheckCase.model_validate_json(line)
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    return cases[:limit] if limit is not None else cases


def sync_langsmith_dataset(prompt_id: str, cases: list[CheckCase], client: Any) -> str:
    """Create or upsert synthetic contract-check cases into a LangSmith dataset and return its name."""
    dataset_name = f"bug-finder-checks-{prompt_id}"
    if not client.has_dataset(dataset_name=dataset_name):
        client.create_dataset(
            dataset_name=dataset_name,
            description=f"Synthetic deterministic contract check cases for prompt '{prompt_id}'.",
        )

    existing: dict[str, Any] = {}
    for ex in list(client.list_examples(dataset_name=dataset_name)):
        case_id = (ex.metadata or {}).get("case_id")
        if case_id is not None:
            existing[case_id] = ex

    for case in cases:
        metadata = {"case_id": case.id, "tags": case.tags}
        if case.id not in existing:
            client.create_example(
                inputs=case.inputs,
                outputs=case.expected,
                metadata=metadata,
                dataset_name=dataset_name,
            )
            continue

        ex = existing[case.id]
        if ex.inputs != case.inputs or (ex.outputs or {}) != case.expected:
            client.update_example(
                ex.id,
                inputs=case.inputs,
                outputs=case.expected,
                metadata=metadata,
            )

    return dataset_name
