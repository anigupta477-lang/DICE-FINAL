"""wHACKiest Personalized README Generator package."""

from __future__ import annotations

from whackiest.readme_generator.analyzer import ProjectProfile, analyze_repository
from whackiest.readme_generator.generator import ReadmeGenerationResult, generate_readme
from whackiest.readme_generator.merger import merge_readme
from whackiest.readme_generator.sections import ReadmeSection, build_header, build_sections

__all__ = [
    "ProjectProfile",
    "ReadmeGenerationResult",
    "ReadmeSection",
    "analyze_repository",
    "build_header",
    "build_sections",
    "generate_readme",
    "merge_readme",
]
