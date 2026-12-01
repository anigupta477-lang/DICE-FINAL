from __future__ import annotations

import argparse
import dataclasses
import json
import sys
from pathlib import Path
from typing import Any, Sequence

from whackiest import __version__
from whackiest.config import CATEGORIES, VALID_PREFIXES


def _configure_stdio() -> None:
    """Ensure UTF-8 output where supported on Windows and POSIX."""
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if callable(reconfigure):
            try:
                reconfigure(encoding="utf-8", errors="replace")
            except (OSError, ValueError):
                pass


def _cmd_categories(_args: argparse.Namespace) -> int:
    prefix_w = max(len("Prefix"), *(len(p) for p in VALID_PREFIXES))
    name_w = max(len("Category"), *(len(CATEGORIES[p].name) for p in VALID_PREFIXES))
    purpose_w = max(len("Purpose"), *(len(CATEGORIES[p].purpose) for p in VALID_PREFIXES))

    header = (
        f"{'Prefix':<{prefix_w}}  "
        f"{'Category':<{name_w}}  "
        f"{'Purpose':<{purpose_w}}  "
        f"Example"
    )
    divider = "-" * len(header)
    print(header)
    print(divider)
    for prefix in VALID_PREFIXES:
        info = CATEGORIES[prefix]
        example = info.examples[0] if info.examples else ""
        print(
            f"{info.prefix:<{prefix_w}}  "
            f"{info.name:<{name_w}}  "
            f"{info.purpose:<{purpose_w}}  "
            f"{example}"
        )
    return 0


def _cmd_install(args: argparse.Namespace) -> int:
    from whackiest.commit_classifier import install_hooks

    repo_root = Path(args.repo).resolve() if args.repo else None
    try:
        installed = install_hooks(repo_root=repo_root, force=bool(args.force))
    except Exception as exc:
        print(f"Error installing hooks: {exc}", file=sys.stderr)
        return 1

    print(f"Installed {len(installed)} wHACKiest Git hook(s):")
    for hook_path in installed:
        print(f"  - {hook_path}")
    return 0


def _cmd_classify(args: argparse.Namespace) -> int:
    from whackiest.commit_classifier import classify_staged

    repo_root = Path(args.repo).resolve() if args.repo else None
    use_llm = not bool(args.no_llm)
    try:
        result = classify_staged(repo_root=repo_root, use_llm=use_llm)
    except Exception as exc:
        print(f"Error classifying staged changes: {exc}", file=sys.stderr)
        return 1

    if args.json:
        payload: dict[str, Any] = (
            dataclasses.asdict(result)
            if dataclasses.is_dataclass(result)
            else dict(result.__dict__)
        )
        print(json.dumps(payload, indent=2, ensure_ascii=False))
        return 0

    cat_info = CATEGORIES.get(result.primary_prefix)
    cat_label = f"{result.primary_prefix} ({cat_info.name})" if cat_info else result.primary_prefix
    print(f"Primary Category : {cat_label}")
    print(f"Confidence       : {result.confidence:.0%}")
    print(f"Suggested Commit : {result.suggested_message}")

    if result.is_multi_category and result.secondary_prefixes:
        print(f"Secondary        : {', '.join(result.secondary_prefixes)}")
    if result.is_ambiguous:
        print("Note             : Classification is ambiguous; review alternatives below.")
    if result.alternatives:
        print("Alternatives     :")
        for alt_prefix, alt_msg in result.alternatives:
            print(f"  - [{alt_prefix}] {alt_msg}")
    if result.split_recommendation:
        print(f"Recommendation   : {result.split_recommendation}")
    return 0


def _cmd_validate(args: argparse.Namespace) -> int:
    from whackiest.commit_classifier import validate_commit_message

    is_valid, reason = validate_commit_message(args.message)
    if is_valid:
        print(f"VALID: {reason}")
        return 0
    print(f"INVALID: {reason}", file=sys.stderr)
    return 1


def _cmd_readme(args: argparse.Namespace) -> int:
    from whackiest.readme_generator import generate_readme

    repo_root = Path(args.repo).resolve() if args.repo else Path.cwd().resolve()
    readme_path = Path(args.readme_path) if args.readme_path else None
    problem_file = Path(args.problem_file) if args.problem_file else None
    problem_text = args.problem_text if args.problem_text else None
    use_llm = not bool(args.no_llm)
    write = bool(args.write) and not bool(args.dry_run)

    try:
        result = generate_readme(
            repo_root=repo_root,
            readme_path=readme_path,
            problem_statement_file=problem_file,
            problem_statement_text=problem_text,
            use_llm=use_llm,
            write=write,
        )
    except Exception as exc:
        print(f"Error generating README: {exc}", file=sys.stderr)
        return 1

    if args.dry_run or not write:
        print(result.content)
        return 0

    status = "Updated" if result.changed else "Unchanged"
    category = getattr(result.profile, "primary_category", "unknown")
    print(f"{status} {result.output_path} (detected category: {category})")
    if result.generated_sections:
        print(f"Generated sections : {', '.join(result.generated_sections)}")
    if result.preserved_sections:
        print(f"Preserved sections : {', '.join(result.preserved_sections)}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="whackiest",
        description="wHACKiest — Intelligent commit classification and personalized README generation.",
    )
    parser.add_argument(
        "--version",
        action="version",
        version=f"%(prog)s {__version__}",
    )

    subparsers = parser.add_subparsers(dest="command", required=True)

    # install
    p_install = subparsers.add_parser(
        "install",
        help="Install wHACKiest Git hooks into a repository.",
    )
    p_install.add_argument(
        "--force",
        action="store_true",
        help="Overwrite existing hooks without creating backups.",
    )
    p_install.add_argument(
        "--repo",
        metavar="PATH",
        default=None,
        help="Path to the target Git repository (defaults to current directory).",
    )
    p_install.set_defaults(func=_cmd_install)

    # classify
    p_classify = subparsers.add_parser(
        "classify",
        help="Classify currently staged Git changes.",
    )
    p_classify.add_argument(
        "--no-llm",
        action="store_true",
        help="Disable LLM refinement and use deterministic heuristics only.",
    )
    p_classify.add_argument(
        "--json",
        action="store_true",
        help="Output the classification result as JSON.",
    )
    p_classify.add_argument(
        "--repo",
        metavar="PATH",
        default=None,
        help="Path to the target Git repository (defaults to current directory).",
    )
    p_classify.set_defaults(func=_cmd_classify)

    # validate
    p_validate = subparsers.add_parser(
        "validate",
        help="Validate a commit message against the wHACKiest format.",
    )
    p_validate.add_argument(
        "message",
        help="Commit message string to validate.",
    )
    p_validate.set_defaults(func=_cmd_validate)

    # readme
    p_readme = subparsers.add_parser(
        "readme",
        help="Generate a personalized README.md for a repository.",
    )
    p_readme.add_argument(
        "--write",
        action="store_true",
        help="Write the generated README to disk.",
    )
    p_readme.add_argument(
        "--dry-run",
        action="store_true",
        help="Print the generated README to stdout without modifying files.",
    )
    p_readme.add_argument(
        "--no-llm",
        action="store_true",
        help="Disable LLM prose enrichment and use deterministic generation only.",
    )
    p_readme.add_argument(
        "--problem-file",
        metavar="PATH",
        default=None,
        help="Path to the hackathon problem statement markdown file.",
    )
    p_readme.add_argument(
        "--problem-text",
        metavar="TEXT",
        default=None,
        help="Inline hackathon problem statement text.",
    )
    p_readme.add_argument(
        "--readme-path",
        metavar="PATH",
        default=None,
        help="Target README output path (defaults to README.md in the repository).",
    )
    p_readme.add_argument(
        "--repo",
        metavar="PATH",
        default=None,
        help="Path to the target repository (defaults to current directory).",
    )
    p_readme.set_defaults(func=_cmd_readme)

    # categories
    p_categories = subparsers.add_parser(
        "categories",
        help="Display all 9 wHACKiest commit categories and examples.",
    )
    p_categories.set_defaults(func=_cmd_categories)

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    _configure_stdio()
    parser = build_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
