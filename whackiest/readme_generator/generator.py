"""End-to-end personalized README generator orchestrator.

Combines repository analysis, adaptive domain-specific section generation,
optional LLM prose enrichment grounded strictly in discovered repository facts,
and non-destructive merging with any existing README.md.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

from whackiest.readme_generator.analyzer import ProjectProfile, analyze_repository
from whackiest.readme_generator.merger import merge_readme
from whackiest.readme_generator.sections import (
    ReadmeSection,
    build_header,
    build_sections,
)


@dataclass
class ReadmeGenerationResult:
    """Result returned by ``generate_readme``."""

    content: str
    profile: ProjectProfile
    preserved_sections: list[str]
    generated_sections: list[str]
    changed: bool
    output_path: Path


def _enrich_sections_with_llm(
    profile: ProjectProfile,
    sections: list[ReadmeSection],
) -> list[ReadmeSection]:
    """Optionally enrich deterministic section bodies using the configured LLM client.

    Falls back silently to the deterministic sections if no LLM client is
    configured or if the API call fails.
    """
    try:
        from whackiest.config import load_config
        from whackiest.llm import get_llm_client
    except ImportError:
        return sections

    config = load_config(profile.repo_root)
    client = get_llm_client(config)
    if client is None:
        return sections

    # Do not let the LLM rewrite the directory tree section; keep it exact.
    enrichable = [s for s in sections if s.slug not in ("project-structure", "recent-activity")]
    if not enrichable:
        return sections

    system_prompt = (
        "You are a senior technical writer creating a crisp, domain-tailored README.md "
        "for a software repository. You MUST ground every statement strictly in the "
        "provided JSON project facts and draft sections. Never invent files, metrics, "
        "commands, URLs, or libraries not present in the facts. Never use placeholder "
        "text like '[Insert ...]' or 'TODO'. Return ONLY a valid JSON object mapping "
        "each section slug to its improved Markdown body (without the '## Title' heading)."
    )

    draft_map = {s.slug: {"title": s.title, "draft_body": s.body} for s in enrichable}
    user_prompt = (
        "Project facts:\n"
        f"{json.dumps(profile.to_summary_dict(), indent=2)}\n\n"
        "Draft sections to polish (keep concrete file paths, commands, and metrics intact):\n"
        f"{json.dumps(draft_map, indent=2)}\n\n"
        "Return a JSON object: {\"<slug>\": \"<markdown body>\", ...}."
    )

    response = client.complete_json(system_prompt, user_prompt, max_tokens=1600)
    if not isinstance(response, dict):
        return sections

    enriched: list[ReadmeSection] = []
    for sec in sections:
        candidate = response.get(sec.slug)
        if isinstance(candidate, str) and candidate.strip() and "[insert" not in candidate.lower():
            # Strip accidental leading heading if the LLM included one
            cleaned = candidate.strip()
            lines = cleaned.splitlines()
            if lines and lines[0].lstrip().startswith("## "):
                cleaned = "\n".join(lines[1:]).strip()
            if cleaned:
                enriched.append(ReadmeSection(slug=sec.slug, title=sec.title, body=cleaned))
                continue
        enriched.append(sec)

    return enriched


def generate_readme(
    repo_root: Path,
    readme_path: Path | None = None,
    problem_statement_file: Path | None = None,
    problem_statement_text: str | None = None,
    use_llm: bool = True,
    write: bool = False,
) -> ReadmeGenerationResult:
    """Analyze a repository and generate a personalized, non-destructive README.md."""
    root = Path(repo_root).resolve()
    target_path = (
        (readme_path if readme_path.is_absolute() else root / readme_path)
        if readme_path is not None
        else root / "README.md"
    )

    profile = analyze_repository(
        repo_root=root,
        problem_statement_file=problem_statement_file,
        problem_statement_text=problem_statement_text,
    )

    header = build_header(profile)
    sections = build_sections(profile)
    if use_llm:
        sections = _enrich_sections_with_llm(profile, sections)

    existing_content: str | None = None
    if target_path.is_file():
        existing_content = target_path.read_text(encoding="utf-8", errors="ignore")

    merged_content, preserved_titles, generated_titles = merge_readme(
        existing_content=existing_content,
        generated_header=header,
        generated_sections=sections,
    )

    normalized_existing = (
        existing_content.replace("\r\n", "\n") if existing_content is not None else None
    )
    normalized_merged = merged_content.replace("\r\n", "\n")
    changed = normalized_existing != normalized_merged

    if write and changed:
        target_path.parent.mkdir(parents=True, exist_ok=True)
        with target_path.open("w", encoding="utf-8", newline="\n") as fh:
            fh.write(normalized_merged)

    return ReadmeGenerationResult(
        content=normalized_merged,
        profile=profile,
        preserved_sections=preserved_titles,
        generated_sections=generated_titles,
        changed=changed,
        output_path=target_path,
    )
