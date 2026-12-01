"""Adaptive, domain-specific Markdown section builders for wHACKiest READMEs.

Produces tailored sections grounded exclusively in concrete facts discovered
by ``analyzer.analyze_repository`` — never generic placeholders.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from whackiest.readme_generator.analyzer import ProjectProfile


CATEGORY_LABELS: dict[str, str] = {
    "ai_ml": "AI / Machine Learning",
    "fintech": "FinTech & Financial Systems",
    "web_app": "Web Application",
    "dev_tool": "Developer Tool",
    "api_service": "API & Backend Service",
    "data_pipeline": "Data Engineering & Pipeline",
}

CATEGORY_BADGE_COLORS: dict[str, str] = {
    "ai_ml": "7c3aed",
    "fintech": "059669",
    "web_app": "2563eb",
    "dev_tool": "d97706",
    "api_service": "0891b2",
    "data_pipeline": "dc2626",
}


@dataclass
class ReadmeSection:
    """A single managed README section."""

    slug: str
    title: str
    body: str

    def render(self) -> str:
        """Render the section wrapped in wHACKiest management markers."""
        clean_body = self.body.strip()
        return (
            f"<!-- whackiest:section:{self.slug}:start -->\n"
            f"## {self.title}\n\n"
            f"{clean_body}\n"
            f"<!-- whackiest:section:{self.slug}:end -->"
        )


def _badge_escape(value: str) -> str:
    return value.replace("-", "--").replace("_", "__").replace(" ", "%20")


def _extract_problem_highlights(problem_statement: str, max_bullets: int = 4) -> list[str]:
    """Pull concise bullet points or key sentences from a problem statement."""
    if not problem_statement.strip():
        return []
    bullets: list[str] = []
    for line in problem_statement.splitlines():
        stripped = line.strip()
        if re.match(r"^[-*•]\s+.+", stripped):
            item = re.sub(r"^[-*•]\s+", "", stripped).strip()
            if 12 <= len(item) <= 220:
                bullets.append(item)
        if len(bullets) >= max_bullets:
            break
    return bullets


def _extract_problem_summary(problem_statement: str) -> str:
    """Extract up to two concise paragraphs from the problem statement."""
    if not problem_statement.strip():
        return ""
    paragraphs: list[str] = []
    current: list[str] = []
    for line in problem_statement.splitlines():
        stripped = line.strip()
        if not stripped:
            if current:
                paragraphs.append(" ".join(current))
                current = []
                if len(paragraphs) >= 2:
                    break
            continue
        if stripped.startswith(("#", "```", "|", "---", "<!--", "![")):
            if current:
                paragraphs.append(" ".join(current))
                current = []
                if len(paragraphs) >= 2:
                    break
            continue
        if re.match(r"^[-*•]\s+", stripped):
            if current:
                paragraphs.append(" ".join(current))
                current = []
            continue
        current.append(stripped)
    if current and len(paragraphs) < 2:
        paragraphs.append(" ".join(current))
    joined = "\n\n".join(paragraphs).strip()
    if len(joined) > 650:
        joined = joined[:647].rsplit(" ", 1)[0] + "..."
    return joined


def _format_bullets(items: list[str], empty_fallback: str | None = None) -> str:
    if not items:
        return empty_fallback or ""
    return "\n".join(f"- {item}" for item in items)


def _format_tech_stack_table(profile: ProjectProfile) -> str:
    rows: list[tuple[str, str]] = []
    if profile.languages:
        lang_str = ", ".join(
            f"{lang} ({count} file{'s' if count != 1 else ''})"
            for lang, count in list(profile.languages.items())[:5]
        )
        rows.append(("Languages", lang_str))
    if profile.frameworks:
        rows.append(("Frameworks", ", ".join(profile.frameworks[:10])))
    if profile.libraries:
        rows.append(("Libraries", ", ".join(profile.libraries[:12])))
    if profile.tools:
        rows.append(("Tooling & CI", ", ".join(profile.tools[:8])))
    if profile.license_name:
        rows.append(("License", profile.license_name))

    if not rows:
        rows.append(("Runtime", "Standard library / zero external runtime dependencies"))

    lines = ["| Layer | Technologies |", "| --- | --- |"]
    for layer, tech in rows:
        lines.append(f"| **{layer}** | {tech} |")
    return "\n".join(lines)


def _format_setup_block(profile: ProjectProfile, include_install_heading: bool = True) -> str:
    parts: list[str] = []

    if profile.install_commands:
        block = "```bash\n" + "\n".join(profile.install_commands) + "\n```"
        parts.append(f"### Installation\n\n{block}" if include_install_heading else block)
    else:
        block = (
            "Clone the repository and run directly with your local runtime:\n\n"
            f"```bash\ngit clone <repository-url>\ncd {profile.repo_root.name}\n```"
        )
        parts.append(f"### Installation\n\n{block}" if include_install_heading else block)

    if profile.env_vars:
        env_lines = "\n".join(f"- `{var}`" for var in profile.env_vars[:10])
        parts.append(f"### Configuration & Environment Variables\n\n{env_lines}")

    if profile.run_commands:
        parts.append("### Running the Project\n\n```bash\n" + "\n".join(profile.run_commands[:6]) + "\n```")

    if profile.test_commands:
        parts.append("### Verification & Tests\n\n```bash\n" + "\n".join(profile.test_commands[:4]) + "\n```")

    return "\n\n".join(parts)


def _build_project_structure_section(profile: ProjectProfile) -> ReadmeSection:
    body_parts: list[str] = []
    if profile.directory_tree:
        body_parts.append(f"```text\n{profile.directory_tree}\n```")
    if profile.key_files:
        highlighted = ", ".join(f"`{f}`" for f in profile.key_files[:10])
        body_parts.append(f"**Key files:** {highlighted}")
    return ReadmeSection(
        slug="project-structure",
        title="Project Structure",
        body="\n\n".join(body_parts),
    )


def _build_recent_activity_section(profile: ProjectProfile) -> ReadmeSection | None:
    if not profile.commits_by_prefix:
        return None
    lines = ["Recent changes classified with wHACKiest commit prefixes:", ""]
    for prefix, msgs in profile.commits_by_prefix.items():
        sample = "; ".join(msgs[:3])
        lines.append(f"- **`{prefix}`**: {sample}")
    return ReadmeSection(
        slug="recent-activity",
        title="Recent Development Highlights",
        body="\n".join(lines),
    )


# ---------------------------------------------------------------------------
# Header Builder
# ---------------------------------------------------------------------------


def build_header(profile: ProjectProfile) -> str:
    """Build the top-level README title, badges, and tagline."""
    cat_label = CATEGORY_LABELS.get(profile.primary_category, profile.primary_category.replace("_", " ").title())
    cat_color = CATEGORY_BADGE_COLORS.get(profile.primary_category, "4f46e5")

    badges: list[str] = [
        f"![Category](https://img.shields.io/badge/category-{_badge_escape(cat_label)}-{cat_color})"
    ]
    if profile.languages:
        primary_lang = next(iter(profile.languages.keys()))
        badges.append(
            f"![Language](https://img.shields.io/badge/language-{_badge_escape(primary_lang)}-3776ab)"
        )
    if profile.has_github_actions:
        badges.append("![GitHub Actions](https://img.shields.io/badge/CI-GitHub%20Actions-2088ff)")
    if profile.has_git_hooks:
        badges.append("![Git Hooks](https://img.shields.io/badge/hooks-enabled-10b981)")
    if profile.license_name:
        badges.append(
            f"![License](https://img.shields.io/badge/license-{_badge_escape(profile.license_name)}-64748b)"
        )

    badge_line = " ".join(badges)
    return (
        f"<!-- whackiest:header:start -->\n"
        f"# {profile.name}\n\n"
        f"{badge_line}\n\n"
        f"> {profile.description}\n"
        f"<!-- whackiest:header:end -->"
    )


# ---------------------------------------------------------------------------
# Domain-Specific Section Builders
# ---------------------------------------------------------------------------


def _build_ai_ml_sections(profile: ProjectProfile) -> list[ReadmeSection]:
    sections: list[ReadmeSection] = []

    # 1. Overview & Problem Statement
    overview_parts: list[str] = [profile.description]
    ps_summary = _extract_problem_summary(profile.problem_statement)
    if ps_summary and ps_summary != profile.description:
        overview_parts.append(ps_summary)
    ps_bullets = _extract_problem_highlights(profile.problem_statement)
    if ps_bullets:
        overview_parts.append("**Core objectives:**\n\n" + _format_bullets(ps_bullets))
    sections.append(
        ReadmeSection(
            slug="overview",
            title="Overview & Problem Statement",
            body="\n\n".join(overview_parts),
        )
    )

    # 2. Model Architecture & Pipeline
    arch_parts: list[str] = []
    if profile.ml_artifacts["models"]:
        arch_parts.append(
            "**Detected model definitions & artifacts:**\n\n"
            + _format_bullets(profile.ml_artifacts["models"])
        )
    if profile.ml_artifacts["pipelines"]:
        arch_parts.append(
            "**Training, inference & experimentation scripts:**\n\n"
            + _format_bullets(profile.ml_artifacts["pipelines"])
        )
    if profile.frameworks:
        arch_parts.append(f"**ML Frameworks:** {', '.join(profile.frameworks)}")
    if not arch_parts:
        arch_parts.append(
            f"Built in {', '.join(list(profile.languages.keys())[:3]) or 'Python'} "
            f"across {profile.total_files} repository files."
        )
    sections.append(
        ReadmeSection(
            slug="model-architecture",
            title="Model Architecture & Pipeline",
            body="\n\n".join(arch_parts),
        )
    )

    # 3. Datasets & Preprocessing
    ds_parts: list[str] = []
    if profile.ml_artifacts["datasets"]:
        ds_parts.append(
            "**Datasets & data loaders identified in the repository:**\n\n"
            + _format_bullets(profile.ml_artifacts["datasets"])
        )
    else:
        ds_parts.append(
            "Data ingestion and preprocessing are integrated into the training pipeline "
            f"({', '.join(profile.ml_artifacts['pipelines'][:3]) or 'repository scripts'})."
        )
    sections.append(
        ReadmeSection(
            slug="datasets",
            title="Datasets & Preprocessing",
            body="\n\n".join(ds_parts),
        )
    )

    # 4. Evaluation Metrics & Validation
    eval_parts: list[str] = []
    if profile.ml_artifacts["metrics"]:
        eval_parts.append(
            "**Tracked evaluation metrics:**\n\n"
            + _format_bullets(profile.ml_artifacts["metrics"])
        )
    else:
        eval_parts.append("Model quality is validated through the repository's evaluation and test workflows.")
    if profile.test_commands:
        eval_parts.append(
            "**Run validation suite:**\n\n```bash\n" + "\n".join(profile.test_commands) + "\n```"
        )
    sections.append(
        ReadmeSection(
            slug="evaluation",
            title="Evaluation Metrics & Validation",
            body="\n\n".join(eval_parts),
        )
    )

    # 5. Tech Stack
    sections.append(
        ReadmeSection(
            slug="tech-stack",
            title="Tech Stack",
            body=_format_tech_stack_table(profile),
        )
    )

    # 6. Setup & Usage
    sections.append(
        ReadmeSection(
            slug="setup-usage",
            title="Setup & Usage",
            body=_format_setup_block(profile),
        )
    )

    # 7. Project Structure
    sections.append(_build_project_structure_section(profile))
    return sections


def _build_fintech_sections(profile: ProjectProfile) -> list[ReadmeSection]:
    sections: list[ReadmeSection] = []

    # 1. Financial Use Case & Problem Statement
    overview_parts: list[str] = [profile.description]
    ps_summary = _extract_problem_summary(profile.problem_statement)
    if ps_summary and ps_summary != profile.description:
        overview_parts.append(ps_summary)
    ps_bullets = _extract_problem_highlights(profile.problem_statement)
    if ps_bullets:
        overview_parts.append("**Target financial objectives:**\n\n" + _format_bullets(ps_bullets))
    sections.append(
        ReadmeSection(
            slug="overview",
            title="Financial Use Case & Problem Statement",
            body="\n\n".join(overview_parts),
        )
    )

    # 2. Transaction Workflows
    wf_parts: list[str] = []
    if profile.fintech_artifacts["workflows"]:
        wf_parts.append(
            "**Implemented financial workflows & modules:**\n\n"
            + _format_bullets(profile.fintech_artifacts["workflows"])
        )
    if profile.fintech_artifacts["integrations"]:
        wf_parts.append(
            "**Payment & financial integrations:**\n\n"
            + _format_bullets(profile.fintech_artifacts["integrations"])
        )
    if profile.api_routes:
        wf_parts.append(
            "**Exposed transaction API endpoints:**\n\n"
            + _format_bullets(profile.api_routes[:10])
        )
    if not wf_parts:
        wf_parts.append(
            f"Transaction processing is structured across {profile.total_files} repository files."
        )
    sections.append(
        ReadmeSection(
            slug="transaction-workflows",
            title="Transaction Workflows",
            body="\n\n".join(wf_parts),
        )
    )

    # 3. Security & Compliance Considerations
    sec_parts: list[str] = []
    if profile.fintech_artifacts["security"]:
        sec_parts.append(
            "**Security controls detected in code:**\n\n"
            + _format_bullets(profile.fintech_artifacts["security"])
        )
    if profile.fintech_artifacts["compliance"]:
        sec_parts.append(
            "**Compliance & financial integrity measures:**\n\n"
            + _format_bullets(profile.fintech_artifacts["compliance"])
        )
    if not sec_parts:
        sec_parts.append(
            "- Enforce idempotency keys and exact decimal arithmetic for all monetary operations.\n"
            "- Maintain immutable audit trails and encrypted transport for sensitive financial payloads."
        )
    sections.append(
        ReadmeSection(
            slug="security-compliance",
            title="Security & Compliance Considerations",
            body="\n\n".join(sec_parts),
        )
    )

    # 4. Tech Stack & Architecture
    arch_parts = [_format_tech_stack_table(profile)]
    if profile.entry_points:
        arch_parts.append("**Service entry points:**\n\n" + _format_bullets(profile.entry_points[:8]))
    sections.append(
        ReadmeSection(
            slug="tech-stack",
            title="Tech Stack & Architecture",
            body="\n\n".join(arch_parts),
        )
    )

    # 5. Setup & Verification
    sections.append(
        ReadmeSection(
            slug="setup-verification",
            title="Setup & Verification",
            body=_format_setup_block(profile),
        )
    )

    # 6. Project Structure
    sections.append(_build_project_structure_section(profile))
    return sections


def _build_web_app_sections(profile: ProjectProfile) -> list[ReadmeSection]:
    sections: list[ReadmeSection] = []

    # 1. Overview & Key Features
    overview_parts: list[str] = [profile.description]
    ps_summary = _extract_problem_summary(profile.problem_statement)
    if ps_summary and ps_summary != profile.description:
        overview_parts.append(ps_summary)
    if profile.key_features:
        overview_parts.append("**Key Features:**\n\n" + _format_bullets(profile.key_features[:8]))
    sections.append(
        ReadmeSection(
            slug="overview",
            title="Overview & Key Features",
            body="\n\n".join(overview_parts),
        )
    )

    # 2. System Architecture
    arch_parts: list[str] = []
    if profile.web_artifacts["frontend_stack"]:
        arch_parts.append(f"- **Frontend:** {', '.join(profile.web_artifacts['frontend_stack'])}")
    if profile.web_artifacts["backend_stack"]:
        arch_parts.append(f"- **Backend:** {', '.join(profile.web_artifacts['backend_stack'])}")
    if profile.web_artifacts["pages"]:
        arch_parts.append(
            f"- **Pages & Views:** {', '.join(profile.web_artifacts['pages'][:8])}"
        )
    if profile.web_artifacts["components"]:
        arch_parts.append(
            f"- **UI Components:** {', '.join(profile.web_artifacts['components'][:8])}"
        )
    if profile.api_routes:
        arch_parts.append(
            "\n**API Routes:**\n\n" + _format_bullets(profile.api_routes[:10])
        )
    if not arch_parts:
        arch_parts.append(
            f"Organized across {profile.total_files} files using "
            f"{', '.join(list(profile.languages.keys())[:4]) or 'modern web technologies'}."
        )
    sections.append(
        ReadmeSection(
            slug="architecture",
            title="System Architecture",
            body="\n".join(arch_parts),
        )
    )

    # 3. Tech Stack
    sections.append(
        ReadmeSection(
            slug="tech-stack",
            title="Tech Stack",
            body=_format_tech_stack_table(profile),
        )
    )

    # 4. Installation & Configuration
    setup_parts: list[str] = []
    if profile.install_commands:
        setup_parts.append("```bash\n" + "\n".join(profile.install_commands) + "\n```")
    if profile.env_vars:
        setup_parts.append(
            "**Environment Variables:**\n\n"
            + "\n".join(f"- `{v}`" for v in profile.env_vars[:10])
        )
    if not setup_parts:
        setup_parts.append(_format_setup_block(profile))
    sections.append(
        ReadmeSection(
            slug="installation",
            title="Installation & Configuration",
            body="\n\n".join(setup_parts),
        )
    )

    # 5. Usage & Workflows
    usage_parts: list[str] = []
    if profile.run_commands:
        usage_parts.append(
            "**Start locally:**\n\n```bash\n" + "\n".join(profile.run_commands[:6]) + "\n```"
        )
    if profile.test_commands:
        usage_parts.append(
            "**Run tests:**\n\n```bash\n" + "\n".join(profile.test_commands[:4]) + "\n```"
        )
    if not usage_parts and profile.entry_points:
        usage_parts.append("**Entry points:**\n\n" + _format_bullets(profile.entry_points[:6]))
    if not usage_parts:
        usage_parts.append(
            f"Launch the application from `{profile.repo_root.name}` using the configured runtime scripts."
        )
    sections.append(
        ReadmeSection(
            slug="usage",
            title="Usage & Workflows",
            body="\n\n".join(usage_parts),
        )
    )

    # 6. Project Structure
    sections.append(_build_project_structure_section(profile))
    return sections


def _build_dev_tool_sections(profile: ProjectProfile) -> list[ReadmeSection]:
    sections: list[ReadmeSection] = []

    # 1. Overview & Purpose
    overview_parts: list[str] = [profile.description]
    ps_summary = _extract_problem_summary(profile.problem_statement)
    if ps_summary and ps_summary != profile.description:
        overview_parts.append(ps_summary)
    sections.append(
        ReadmeSection(
            slug="overview",
            title="Overview & Purpose",
            body="\n\n".join(overview_parts),
        )
    )

    # 2. Key Capabilities
    cap_items: list[str] = list(profile.key_features)
    ps_bullets = _extract_problem_highlights(profile.problem_statement, max_bullets=4)
    for b in ps_bullets:
        if b not in cap_items:
            cap_items.append(b)
    if not cap_items:
        cap_items.append(
            f"Lightweight {', '.join(list(profile.languages.keys())[:2]) or 'CLI'} developer utility."
        )
    sections.append(
        ReadmeSection(
            slug="capabilities",
            title="Key Capabilities",
            body=_format_bullets(cap_items[:10]),
        )
    )

    # 3. Installation
    sections.append(
        ReadmeSection(
            slug="installation",
            title="Installation",
            body=_format_setup_block(profile, include_install_heading=False),
        )
    )

    # 4. CLI Commands & Integrations
    cli_parts: list[str] = []
    if profile.dev_tool_artifacts["cli_commands"]:
        cmds = "\n".join(f"- `{cmd}`" for cmd in profile.dev_tool_artifacts["cli_commands"])
        cli_parts.append(f"### CLI Commands\n\n{cmds}")
    if profile.entry_points:
        cli_parts.append("### Entry Points\n\n" + _format_bullets(profile.entry_points[:8]))
    if profile.dev_tool_artifacts["git_hooks"]:
        cli_parts.append(
            "### Git Hooks\n\n" + _format_bullets(profile.dev_tool_artifacts["git_hooks"])
        )
    if profile.dev_tool_artifacts["github_actions"]:
        cli_parts.append(
            "### GitHub Actions\n\n" + _format_bullets(profile.dev_tool_artifacts["github_actions"])
        )
    if profile.dev_tool_artifacts["integrations"]:
        cli_parts.append(
            "### Supported Integrations\n\n"
            + _format_bullets(profile.dev_tool_artifacts["integrations"])
        )
    if not cli_parts:
        cli_parts.append(
            "Invoke the tool via its registered CLI entry point or Python module runner."
        )
    sections.append(
        ReadmeSection(
            slug="cli-integrations",
            title="CLI Commands & Integrations",
            body="\n\n".join(cli_parts),
        )
    )

    # 5. Architecture & Tech Stack
    arch_parts = [_format_tech_stack_table(profile)]
    if profile.key_files:
        arch_parts.append(
            "**Core modules & configuration:** "
            + ", ".join(f"`{f}`" for f in profile.key_files[:10])
        )
    sections.append(
        ReadmeSection(
            slug="architecture",
            title="Architecture",
            body="\n\n".join(arch_parts),
        )
    )

    # 6. Project Structure
    sections.append(_build_project_structure_section(profile))
    return sections


def _build_api_service_sections(profile: ProjectProfile) -> list[ReadmeSection]:
    sections = _build_web_app_sections(profile)
    # Customize overview & architecture titles for API focus
    for s in sections:
        if s.slug == "overview":
            s.title = "API Overview & Purpose"
        elif s.slug == "architecture":
            s.title = "Endpoints & Service Architecture"
    return sections


def _build_data_pipeline_sections(profile: ProjectProfile) -> list[ReadmeSection]:
    sections: list[ReadmeSection] = []
    overview_parts = [profile.description]
    ps_summary = _extract_problem_summary(profile.problem_statement)
    if ps_summary and ps_summary != profile.description:
        overview_parts.append(ps_summary)
    sections.append(
        ReadmeSection(
            slug="overview",
            title="Overview & Data Objectives",
            body="\n\n".join(overview_parts),
        )
    )

    pipe_parts: list[str] = []
    if profile.data_artifacts["pipelines"]:
        pipe_parts.append("**Pipeline modules:**\n\n" + _format_bullets(profile.data_artifacts["pipelines"]))
    if profile.data_artifacts["sources"]:
        pipe_parts.append("**Data sources:**\n\n" + _format_bullets(profile.data_artifacts["sources"]))
    if not pipe_parts:
        pipe_parts.append(f"Data workflows implemented across {profile.total_files} repository files.")
    sections.append(
        ReadmeSection(
            slug="pipeline-architecture",
            title="Pipeline Architecture & Data Flow",
            body="\n\n".join(pipe_parts),
        )
    )

    sections.append(
        ReadmeSection(
            slug="tech-stack",
            title="Tech Stack",
            body=_format_tech_stack_table(profile),
        )
    )
    sections.append(
        ReadmeSection(
            slug="setup-usage",
            title="Setup & Execution",
            body=_format_setup_block(profile),
        )
    )
    sections.append(_build_project_structure_section(profile))
    return sections


def build_sections(profile: ProjectProfile) -> list[ReadmeSection]:
    """Build an ordered list of adaptive ReadmeSection objects for the profile."""
    builders = {
        "ai_ml": _build_ai_ml_sections,
        "fintech": _build_fintech_sections,
        "web_app": _build_web_app_sections,
        "dev_tool": _build_dev_tool_sections,
        "api_service": _build_api_service_sections,
        "data_pipeline": _build_data_pipeline_sections,
    }
    builder = builders.get(profile.primary_category, _build_web_app_sections)
    sections = builder(profile)

    existing_slugs = {s.slug for s in sections}

    # Blend relevant secondary-domain sections for hybrid repositories
    for secondary in profile.secondary_categories:
        if secondary == "ai_ml" and "model-architecture" not in existing_slugs:
            if profile.ml_artifacts["models"] or profile.ml_artifacts["metrics"]:
                ml_bits: list[str] = []
                if profile.ml_artifacts["models"]:
                    ml_bits.append("**Models:** " + ", ".join(profile.ml_artifacts["models"][:6]))
                if profile.ml_artifacts["metrics"]:
                    ml_bits.append("**Metrics:** " + ", ".join(profile.ml_artifacts["metrics"][:6]))
                sections.insert(
                    max(1, len(sections) - 1),
                    ReadmeSection(
                        slug="ml-components",
                        title="AI / ML Components",
                        body="\n\n".join(ml_bits),
                    ),
                )
                existing_slugs.add("ml-components")
        elif secondary == "fintech" and "security-compliance" not in existing_slugs:
            if profile.fintech_artifacts["security"] or profile.fintech_artifacts["compliance"]:
                sec_bits = (
                    profile.fintech_artifacts["security"][:5]
                    + profile.fintech_artifacts["compliance"][:5]
                )
                sections.insert(
                    max(1, len(sections) - 1),
                    ReadmeSection(
                        slug="security-compliance",
                        title="Security & Compliance Considerations",
                        body=_format_bullets(sec_bits),
                    ),
                )
                existing_slugs.add("security-compliance")
        elif secondary == "dev_tool" and "cli-integrations" not in existing_slugs:
            if profile.dev_tool_artifacts["cli_commands"] or profile.dev_tool_artifacts["github_actions"]:
                dt_bits: list[str] = []
                if profile.dev_tool_artifacts["cli_commands"]:
                    dt_bits.append(
                        "**CLI Commands:** "
                        + ", ".join(f"`{c}`" for c in profile.dev_tool_artifacts["cli_commands"][:8])
                    )
                if profile.dev_tool_artifacts["github_actions"]:
                    dt_bits.append(
                        "**GitHub Actions:**\n\n"
                        + _format_bullets(profile.dev_tool_artifacts["github_actions"][:4])
                    )
                sections.insert(
                    max(1, len(sections) - 1),
                    ReadmeSection(
                        slug="cli-integrations",
                        title="CLI & Automation Integrations",
                        body="\n\n".join(dt_bits),
                    ),
                )
                existing_slugs.add("cli-integrations")

    # Append recent wHACKiest commit highlights if present
    activity = _build_recent_activity_section(profile)
    if activity is not None:
        sections.append(activity)

    return sections
