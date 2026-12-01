"""Part 1: Intelligent Commit Classification and Git Pre-commit Hooks."""

from __future__ import annotations

from whackiest.commit_classifier.classifier import (
    ClassificationResult,
    classify_diff,
    classify_staged,
)
from whackiest.commit_classifier.diff_parser import (
    DiffHunk,
    FileDiff,
    ParsedDiff,
    get_staged_diff,
    parse_diff,
)
from whackiest.commit_classifier.hook_runner import (
    install_hooks,
    run_commit_msg,
    run_pre_commit,
    run_prepare_commit_msg,
)
from whackiest.commit_classifier.message_generator import (
    generate_alternatives,
    generate_commit_message,
    validate_commit_message,
)

__all__ = [
    "ClassificationResult",
    "DiffHunk",
    "FileDiff",
    "ParsedDiff",
    "classify_diff",
    "classify_staged",
    "generate_alternatives",
    "generate_commit_message",
    "get_staged_diff",
    "install_hooks",
    "parse_diff",
    "run_commit_msg",
    "run_pre_commit",
    "run_prepare_commit_msg",
    "validate_commit_message",
]
