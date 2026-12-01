"""Concrete wHACKiest commit message generator and validator."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Iterable

from whackiest.commit_classifier.diff_parser import FileDiff, ParsedDiff

try:
    from whackiest.config import VALID_PREFIXES
except ImportError:  # pragma: no cover - fallback if imported standalone
    VALID_PREFIXES = (
        "whack",
        "unbreak",
        "polish",
        "brainwave",
        "experiment",
        "blueprint",
        "scribble",
        "tune",
        "checkpoint",
    )

MAX_SUBJECT_LEN = 72

_GIT_SYSTEM_PREFIXES = (
    "Merge ",
    "Revert ",
    "fixup! ",
    "squash! ",
    "amend! ",
)

_COMMIT_FORMAT_RE = re.compile(r"^([a-z][a-z0-9_-]*):\s+(.+)$")

_GENERIC_FILENAMES = {
    "index",
    "main",
    "app",
    "init",
    "__init__",
    "mod",
    "lib",
    "utils",
    "helpers",
    "common",
    "types",
    "models",
    "views",
    "routes",
    "styles",
    "style",
    "page",
    "layout",
    "config",
}

_LEADING_VERBS = {
    "add",
    "create",
    "implement",
    "build",
    "fix",
    "resolve",
    "handle",
    "patch",
    "update",
    "improve",
    "refine",
    "polish",
    "refactor",
    "restructure",
    "extract",
    "optimize",
    "cache",
    "speed",
    "prototype",
    "explore",
    "test",
    "verify",
    "validate",
    "document",
    "remove",
    "delete",
    "rename",
    "move",
}

_ACRONYMS = {
    "api",
    "ui",
    "ux",
    "ml",
    "ai",
    "llm",
    "rag",
    "sql",
    "db",
    "jwt",
    "sso",
    "cli",
    "sdk",
    "css",
    "html",
    "json",
    "yaml",
    "http",
    "https",
    "url",
    "uri",
    "oauth",
    "readme",
    "ci",
    "cd",
}


def validate_commit_message(message: str) -> tuple[bool, str]:
    """Validate that a commit message follows `<prefix>: <description>`.

    Ignores Git comment lines (`# ...`) and allows Git-generated merge/revert/
    fixup/squash/amend messages.
    """
    subject = ""
    for line in (message or "").splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        subject = stripped
        break

    if not subject:
        return False, "Commit message is empty."

    for sys_prefix in _GIT_SYSTEM_PREFIXES:
        if subject.startswith(sys_prefix):
            return True, "Git system commit message allowed."

    match = _COMMIT_FORMAT_RE.match(subject)
    if not match:
        prefixes_str = ", ".join(VALID_PREFIXES)
        return (
            False,
            f"Invalid format: '{subject}'. Expected '<prefix>: <description>' "
            f"with prefix in ({prefixes_str}).",
        )

    prefix, description = match.group(1), match.group(2).strip()
    if prefix not in VALID_PREFIXES:
        prefixes_str = ", ".join(VALID_PREFIXES)
        return (
            False,
            f"Unknown prefix '{prefix}'. Must be one of: {prefixes_str}.",
        )

    if len(description) < 3:
        return (
            False,
            f"Description '{description}' is too short. Provide a concise description (>= 3 chars).",
        )

    return True, f"Valid wHACKiest commit message ({prefix})."


def _humanize_identifier(name: str) -> str:
    """Convert camelCase, PascalCase, snake_case, or kebab-case to readable words."""
    if not name:
        return ""
    cleaned = name.strip(" _-/")
    # Strip common test/handler prefixes cleanly
    cleaned = re.sub(r"^test_", "", cleaned)
    cleaned = re.sub(r"_test$", "", cleaned)
    cleaned = re.sub(r"\.test$|\.spec$", "", cleaned)
    # Split camelCase / PascalCase
    spaced = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", cleaned)
    spaced = re.sub(r"([A-Z]+)([A-Z][a-z])", r"\1 \2", spaced)
    spaced = re.sub(r"[_./-]+", " ", spaced)
    words: list[str] = []
    for token in spaced.split():
        lower = token.lower()
        if lower in _ACRONYMS and lower in {"api", "ui", "ux", "ml", "ai", "llm", "rag", "sql", "jwt", "cli", "css", "readme"}:
            words.append(lower.upper() if lower != "readme" else "README")
        else:
            words.append(lower)
    return " ".join(words).strip()


def _subject_from_path(path: str) -> str:
    """Derive a concrete human-readable subject from a file path."""
    p = Path(path)
    stem = p.stem
    stem_lower = stem.lower()

    if stem_lower == "readme":
        return "README documentation"
    if stem_lower == "changelog":
        return "changelog"
    if stem_lower == "contributing":
        return "contributing guide"

    # Strip test suffixes/prefixes on filenames
    clean_stem = re.sub(r"^(?:test_)|(?:_test|\.test|\.spec)$", "", stem, flags=re.IGNORECASE)
    parts = [part for part in p.parts[:-1] if part.lower() not in {"src", "lib", "app", "pkg", "packages", "internal"}]
    parent = parts[-1] if parts else ""

    if clean_stem.lower() in _GENERIC_FILENAMES and parent:
        base = _humanize_identifier(parent)
        if stem_lower in {"styles", "style", "css"}:
            return f"{base} styling"
        if stem_lower in {"layout"}:
            return f"{base} layout"
        return base

    subject = _humanize_identifier(clean_stem or stem)
    # Add parent context if stem is very short (1 word) and parent adds meaning
    if (
        parent
        and len(subject.split()) == 1
        and parent.lower() not in {"tests", "test", "docs", "doc", "experiments", "components", "styles"}
        and parent.lower() != clean_stem.lower()
    ):
        parent_words = _humanize_identifier(parent)
        if parent_words and parent_words not in subject:
            subject = f"{parent_words} {subject}"

    if p.suffix.lower() in {".md", ".rst", ".adoc"} and "guide" not in subject and "readme" not in subject.lower():
        if stem_lower in {"install", "installation", "setup", "quickstart", "getting_started", "getting-started"}:
            return f"{subject} guide"
        return f"{subject} docs"

    return subject


def _detect_specific_issue_phrase(files: list[FileDiff]) -> str | None:
    """Detect concrete bug-fix issue phrases from added/removed lines."""
    added = "\n".join(line for f in files for line in f.added_lines).lower()
    if "timeout" in added:
        return "timeout issue"
    if "zerodivision" in added or "== 0" in added or "!= 0" in added:
        return "division by zero error"
    if "is none" in added or "null" in added or "undefined" in added or "?." in added:
        return "null handling"
    if "keyerror" in added or ".get(" in added:
        return "missing key handling"
    if "indexerror" in added or "bounds" in added or "out of range" in added:
        return "index bounds check"
    if "retry" in added or "backoff" in added:
        return "retry handling"
    if "encode" in added or "utf-8" in added or "unicode" in added:
        return "encoding issue"
    if "sanitize" in added or "escape" in added:
        return "input sanitization"
    if "race" in added or "lock" in added or "deadlock" in added:
        return "race condition"
    return None


def _detect_perf_phrase(files: list[FileDiff]) -> str | None:
    """Detect concrete performance optimization phrases from diff lines."""
    added = "\n".join(line for f in files for line in f.added_lines).lower()
    if "lru_cache" in added or "memoize" in added or "usememo" in added or "cache" in added:
        return "caching"
    if "batch" in added or "bulk_insert" in added or "executemany" in added:
        return "query batching"
    if "create index" in added or "idx_" in added or "index" in added:
        return "database indexing"
    if "pool" in added or "threadpoolexecutor" in added or "asyncio.gather" in added:
        return "concurrent pooling"
    if "debounce" in added or "throttle" in added:
        return "event throttling"
    if "lazy" in added or "paginate" in added or "stream" in added:
        return "lazy loading"
    return None


def _detect_ui_phrase(files: list[FileDiff]) -> str | None:
    """Detect concrete UI/UX improvement phrases from diff lines."""
    added = "\n".join(line for f in files for line in f.added_lines).lower()
    if "dark" in added and ("theme" in added or "dark:" in added):
        return "dark mode styling"
    if "aria-" in added or "role=" in added or "tabindex" in added:
        return "accessibility attributes"
    if "@media" in added or "responsive" in added:
        return "responsive layout"
    if "animation" in added or "@keyframes" in added or "transition" in added:
        return "UI transitions"
    if "grid" in added or "flex" in added or "layout" in added:
        return "layout"
    if "padding" in added or "margin" in added or "border-radius" in added or "color" in added:
        return "styling"
    return None


def _pick_best_subject(files: list[FileDiff], prefix: str) -> str:
    """Choose the most informative subject phrase from the relevant files."""
    if not files:
        return "staged changes"

    # Prefer routes for new API features
    if prefix == "whack":
        for f in files:
            if f.routes:
                route_clean = _humanize_identifier(f.routes[0].strip("/").replace("/", " "))
                if route_clean:
                    return f"{route_clean} endpoint"

    # Prefer UI component names for polish
    if prefix == "polish":
        for f in files:
            if f.components:
                comp = _humanize_identifier(f.components[0])
                ui_hint = _detect_ui_phrase(files)
                if ui_hint and ui_hint not in comp:
                    return f"{comp} {ui_hint}"
                return comp

    # Prefer symbols when concrete and not overly generic
    for f in files:
        if f.extension in {".md", ".rst", ".adoc"}:
            continue
        for sym in f.symbols:
            human = _humanize_identifier(sym)
            if human and len(human) >= 3 and human not in {"init", "run", "get", "set", "data", "item"}:
                if prefix == "unbreak":
                    issue = _detect_specific_issue_phrase([f])
                    if issue and issue.split()[0] not in human:
                        return f"{human} {issue}"
                elif prefix == "tune":
                    perf = _detect_perf_phrase([f])
                    if perf and perf.split()[0] not in human:
                        return f"{human} with {perf}"
                return human

    # Fallback to file path(s)
    primary_subject = _subject_from_path(files[0].path)

    if prefix == "unbreak":
        issue = _detect_specific_issue_phrase(files)
        if issue and issue.split()[0] not in primary_subject:
            return f"{primary_subject} {issue}"
    elif prefix == "tune":
        perf = _detect_perf_phrase(files)
        if perf and perf.split()[0] not in primary_subject:
            return f"{primary_subject} {perf}"
    elif prefix == "polish":
        ui_hint = _detect_ui_phrase(files)
        if ui_hint and ui_hint.split()[0] not in primary_subject:
            return f"{primary_subject} {ui_hint}"

    if len(files) > 1:
        second_subject = _subject_from_path(files[1].path)
        if (
            second_subject
            and second_subject != primary_subject
            and len(primary_subject) + len(second_subject) < 38
        ):
            return f"{primary_subject} and {second_subject}"

    return primary_subject


def _choose_verb(prefix: str, files: list[FileDiff]) -> str:
    """Choose a clean lowercase imperative verb for the prefix and file statuses."""
    all_added = bool(files) and all(f.status == "A" for f in files)
    all_deleted = bool(files) and all(f.status == "D" for f in files)
    any_renamed = any(f.status == "R" for f in files)

    if all_deleted:
        return "remove"

    if prefix == "whack":
        return "add" if all_added or any(f.status == "A" for f in files) else "implement"
    if prefix == "unbreak":
        issue = _detect_specific_issue_phrase(files)
        return "resolve" if issue and "issue" in issue else "fix"
    if prefix == "polish":
        return "improve"
    if prefix == "brainwave":
        return "implement" if all_added else "update"
    if prefix == "experiment":
        return "prototype"
    if prefix == "blueprint":
        return "restructure" if any_renamed else "refactor"
    if prefix == "scribble":
        return "add" if all_added else "update"
    if prefix == "tune":
        return "optimize"
    if prefix == "checkpoint":
        return "add" if all_added or any(f.status == "A" for f in files) else "update"
    return "update"


def _compose_description(verb: str, subject: str, prefix: str) -> str:
    """Combine verb and subject without awkward repetition."""
    subj = re.sub(r"\s+", " ", subject).strip(" .,:;")
    if not subj:
        subj = "staged changes"

    first_word = subj.split()[0].lower()
    if first_word in _LEADING_VERBS:
        description = subj
    else:
        description = f"{verb} {subj}"

    if prefix == "checkpoint" and "test" not in description.lower() and "spec" not in description.lower():
        description = f"{description} tests"

    # Lowercase first character unless it starts with an uppercase acronym like API/README
    words = description.split()
    if words and not words[0].isupper():
        description = description[0].lower() + description[1:]

    return description.rstrip(".")


def _truncate_message(prefix: str, description: str, max_len: int = MAX_SUBJECT_LEN) -> str:
    """Format `<prefix>: <description>` within max_len without mid-word truncation."""
    full = f"{prefix}: {description}"
    if len(full) <= max_len:
        return full

    budget = max_len - len(prefix) - 2
    if budget <= 10:
        return full[:max_len].rstrip()

    trimmed = description[:budget]
    if " " in trimmed:
        trimmed = trimmed.rsplit(" ", 1)[0]
    trimmed = trimmed.rstrip(" ,;:-")
    return f"{prefix}: {trimmed}"


def generate_commit_message(
    parsed: ParsedDiff,
    prefix: str,
    relevant_files: list[FileDiff] | None = None,
) -> str:
    """Generate a concise, concrete `<prefix>: <description>` commit message."""
    safe_prefix = prefix if prefix in VALID_PREFIXES else "whack"
    files = relevant_files if relevant_files else parsed.files
    subject = _pick_best_subject(files, safe_prefix)
    verb = _choose_verb(safe_prefix, files)
    description = _compose_description(verb, subject, safe_prefix)
    return _truncate_message(safe_prefix, description)


def generate_alternatives(
    parsed: ParsedDiff,
    prefixes: Iterable[str],
    files_by_category: dict[str, list[FileDiff]] | None = None,
) -> list[tuple[str, str]]:
    """Generate `(prefix, suggested_message)` alternatives for candidate prefixes."""
    result: list[tuple[str, str]] = []
    seen: set[str] = set()
    for pref in prefixes:
        if pref in VALID_PREFIXES and pref not in seen:
            seen.add(pref)
            rel_files = (files_by_category or {}).get(pref) or parsed.files
            result.append((pref, generate_commit_message(parsed, pref, relevant_files=rel_files)))
    return result
