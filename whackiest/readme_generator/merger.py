"""Non-destructive README merger that preserves human-written documentation.

Parses an existing README.md into preamble + heading-delimited sections,
updates only wHACKiest-managed sections, and preserves:
- Blocks wrapped in ``<!-- whackiest:preserve:start --> ... <!-- whackiest:preserve:end -->``
- Sections marked with ``<!-- manual -->``
- Human-authored custom sections (e.g., Team, Demo Video, Roadmap, License)
- Custom top-level badges or banners outside the managed header
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from whackiest.readme_generator.sections import ReadmeSection


HEADER_BLOCK_RE = re.compile(
    r"<!--\s*whackiest:header:start\s*-->.*?<!--\s*whackiest:header:end\s*-->",
    re.DOTALL | re.IGNORECASE,
)
PRESERVE_BLOCK_RE = re.compile(
    r"<!--\s*whackiest:preserve:start\s*-->.*?<!--\s*whackiest:preserve:end\s*-->",
    re.DOTALL | re.IGNORECASE,
)
MANAGED_START_RE = re.compile(
    r"<!--\s*whackiest:section:([a-z0-9_-]+)(?::start)?\s*-->",
    re.IGNORECASE,
)
MANAGED_END_RE = re.compile(
    r"<!--\s*whackiest:section:[a-z0-9_-]+:end\s*-->",
    re.IGNORECASE,
)
MANUAL_MARKER_RE = re.compile(r"<!--\s*manual\s*-->", re.IGNORECASE)
PRESERVE_START_RE = re.compile(r"<!--\s*whackiest:preserve:start\s*-->", re.IGNORECASE)
HEADING2_RE = re.compile(r"^##\s+(.+?)\s*$")
FENCE_RE = re.compile(r"^\s*(```|~~~)")


@dataclass
class ParsedSection:
    """A top-level ``## `` section parsed from an existing README."""

    title: str
    slug: str
    raw_text: str
    managed_slug: str | None
    is_preserved: bool


def _slugify(title: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")
    return slug or "section"


def _parse_existing_readme(existing_content: str) -> tuple[str, list[ParsedSection]]:
    """Split an existing README into preamble and ``## `` sections, respecting code fences."""
    lines = existing_content.splitlines()
    in_fence = False
    fence_char = ""

    preamble_lines: list[str] = []
    section_chunks: list[tuple[str, list[str]]] = []
    current_title: str | None = None
    current_lines: list[str] = []
    pending_prefix_lines: list[str] = []

    for line in lines:
        fence_m = FENCE_RE.match(line)
        if fence_m:
            marker = fence_m.group(1)
            if not in_fence:
                in_fence = True
                fence_char = marker[0]
            elif marker[0] == fence_char:
                in_fence = False
                fence_char = ""

        if not in_fence:
            # Capture a managed section start marker immediately preceding a ## heading
            if MANAGED_START_RE.fullmatch(line.strip()):
                if current_title is not None:
                    section_chunks.append((current_title, current_lines))
                    current_title = None
                    current_lines = []
                pending_prefix_lines.append(line)
                continue

            h2_m = HEADING2_RE.match(line)
            if h2_m:
                if current_title is not None:
                    section_chunks.append((current_title, current_lines))
                current_title = h2_m.group(1).strip()
                current_lines = pending_prefix_lines + [line]
                pending_prefix_lines = []
                continue

        if pending_prefix_lines:
            if current_title is None:
                preamble_lines.extend(pending_prefix_lines)
            else:
                current_lines.extend(pending_prefix_lines)
            pending_prefix_lines = []

        if current_title is None:
            preamble_lines.append(line)
        else:
            current_lines.append(line)

    if current_title is not None:
        section_chunks.append((current_title, current_lines))
    if pending_prefix_lines:
        preamble_lines.extend(pending_prefix_lines)

    parsed_sections: list[ParsedSection] = []
    for title, sec_lines in section_chunks:
        raw_text = "\n".join(sec_lines).strip()
        m_managed = MANAGED_START_RE.search(raw_text)
        managed_slug = m_managed.group(1).lower() if m_managed else None
        is_preserved = bool(
            PRESERVE_START_RE.search(raw_text) or MANUAL_MARKER_RE.search(raw_text)
        )
        parsed_sections.append(
            ParsedSection(
                title=title,
                slug=_slugify(title),
                raw_text=raw_text,
                managed_slug=managed_slug,
                is_preserved=is_preserved,
            )
        )

    return "\n".join(preamble_lines).strip(), parsed_sections


def _extract_custom_preamble_extras(preamble: str) -> list[str]:
    """Extract custom preserve blocks and non-managed badges/banners from preamble."""
    if not preamble.strip():
        return []

    # Remove any previously generated header block so we don't duplicate it
    remainder = HEADER_BLOCK_RE.sub("", preamble).strip()
    if not remainder:
        return []

    extras: list[str] = []

    # 1. Explicit preserve blocks in the preamble
    for m in PRESERVE_BLOCK_RE.finditer(remainder):
        block = m.group(0).strip()
        if block:
            extras.append(block)
    remainder_no_preserve = PRESERVE_BLOCK_RE.sub("", remainder).strip()

    # 2. Custom badges or banner images (outside generated header)
    badge_or_banner_lines: list[str] = []
    for line in remainder_no_preserve.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        if (
            stripped.startswith(("![", "[![", "<img ", "<p align=", "<a href="))
            and "img.shields.io/badge/category-" not in stripped
        ):
            badge_or_banner_lines.append(line)
    if badge_or_banner_lines:
        extras.append("\n".join(badge_or_banner_lines).strip())

    return extras


def merge_readme(
    existing_content: str | None,
    generated_header: str,
    generated_sections: list[ReadmeSection],
) -> tuple[str, list[str], list[str]]:
    """Merge generated README sections into existing README content non-destructively.

    Returns:
        (merged_content, preserved_section_titles, generated_section_titles)
    """
    if not existing_content or not existing_content.strip():
        parts = [generated_header.strip()] + [s.render() for s in generated_sections]
        merged = "\n\n".join(parts).rstrip() + "\n"
        return merged, [], [s.title for s in generated_sections]

    preamble, existing_sections = _parse_existing_readme(existing_content)
    preamble_extras = _extract_custom_preamble_extras(preamble)

    # Index generated sections by slug and normalized title slug
    gen_by_slug: dict[str, ReadmeSection] = {}
    gen_by_title_slug: dict[str, ReadmeSection] = {}
    for sec in generated_sections:
        gen_by_slug[sec.slug.lower()] = sec
        gen_by_title_slug[_slugify(sec.title)] = sec

    # Identify preserved sections from existing README:
    # - Explicitly marked with <!-- whackiest:preserve:start --> or <!-- manual -->
    # - Unmanaged human-written sections whose title doesn't match a generated section
    preserved_overrides: dict[str, ParsedSection] = {}
    custom_human_sections: list[ParsedSection] = []
    preserved_titles: list[str] = []

    for esec in existing_sections:
        matched_gen = (
            gen_by_slug.get(esec.managed_slug)
            if esec.managed_slug
            else gen_by_slug.get(esec.slug) or gen_by_title_slug.get(esec.slug)
        )

        if esec.is_preserved:
            preserved_titles.append(esec.title)
            if matched_gen is not None:
                preserved_overrides[matched_gen.slug] = esec
            else:
                custom_human_sections.append(esec)
        elif esec.managed_slug is not None:
            # Previously managed by wHACKiest and not marked preserve -> replace cleanly
            continue
        elif matched_gen is None:
            # Human-authored custom section (e.g., Team, Demo Video, Roadmap, License)
            preserved_titles.append(esec.title)
            custom_human_sections.append(esec)
        else:
            # Existing unmanaged section with same heading as a generated section ->
            # preserve any inner preserve blocks if present, otherwise refresh
            continue

    output_blocks: list[str] = [generated_header.strip()]
    for extra in preamble_extras:
        output_blocks.append(extra)

    generated_titles: list[str] = []
    for sec in generated_sections:
        if sec.slug in preserved_overrides:
            output_blocks.append(preserved_overrides[sec.slug].raw_text)
        else:
            output_blocks.append(sec.render())
            generated_titles.append(sec.title)

    # Append preserved human-authored custom sections cleanly at the end
    for custom_sec in custom_human_sections:
        output_blocks.append(custom_sec.raw_text)

    merged = "\n\n".join(b.strip() for b in output_blocks if b.strip()).rstrip() + "\n"
    return merged, preserved_titles, generated_titles
