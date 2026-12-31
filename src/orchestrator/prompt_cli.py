"""Developer CLI toolkit for inspecting and diffing versioned prompts."""

from __future__ import annotations

import argparse
from pathlib import Path

from src.orchestrator.prompt_registry import (
    PROMPTS_DIR,
    active_version,
    diff_prompts,
    list_prompts,
    load_manifest,
    load_prompt,
)


class _Args:
    """What `build_parser` stores. argparse gives no types, so they are stated once, here, beside the parser.

    `list` stores only the first two, `show` adds the next two, and `diff` stores all but `version`.
    It is not an `argparse.Namespace`, because that type accepts every attribute name, also a misspelled one.
    """

    prompts_dir: Path
    command: str
    prompt_id: str
    version: str | None
    from_version: str
    to_version: str
    include_frontmatter: bool


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Inspect and compare versioned pipeline prompts.")
    parser.add_argument("--prompts-dir", type=Path, default=PROMPTS_DIR, help="Root prompts directory.")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("list", help="List all registered prompts, active version, and hashes.")

    show_p = sub.add_parser("show", help="Display metadata and body for a prompt version.")
    show_p.add_argument("prompt_id", help="Prompt ID (e.g. extract_bug_intent).")
    show_p.add_argument("--version", default=None, help="Immutable version (defaults to manifest active).")

    diff_p = sub.add_parser("diff", help="Show a unified diff between two immutable prompt versions.")
    diff_p.add_argument("prompt_id", help="Prompt ID to compare.")
    diff_p.add_argument("from_version", help="Baseline version (e.g. v1).")
    diff_p.add_argument("to_version", help="Candidate version (e.g. v2).")
    diff_p.add_argument(
        "--include-frontmatter",
        action="store_true",
        help="Include YAML frontmatter lines in the unified diff.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv, namespace=_Args())
    prompts_dir = args.prompts_dir

    if args.command == "list":
        manifest = load_manifest(prompts_dir)
        for prompt_id, versions in list_prompts(prompts_dir).items():
            found = active_version(manifest, prompt_id)
            active = "-" if found is None else found
            spec = load_prompt(prompt_id, active if active != "-" else versions[-1], prompts_dir=prompts_dir)
            print(
                f"{prompt_id:24} active={active:<4} versions={','.join(versions):<10} "
                f"hash={spec.content_hash}  domain={spec.domain}"
            )
        return 0

    if args.command == "show":
        spec = load_prompt(args.prompt_id, args.version, prompts_dir=prompts_dir)
        print(f"ref:            {spec.ref}")
        print(f"stage:          {spec.stage}")
        print(f"domain:         {spec.domain}")
        print(f"output_schema:  {spec.output_schema}")
        print(f"responsibility: {spec.responsibility}")
        print("---")
        print(spec.body)
        return 0

    diff_text = diff_prompts(
        args.prompt_id,
        args.from_version,
        args.to_version,
        include_frontmatter=args.include_frontmatter,
        prompts_dir=prompts_dir,
    )
    print(diff_text if diff_text else f"No differences between {args.from_version} and {args.to_version}.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
