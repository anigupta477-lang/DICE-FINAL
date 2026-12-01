"""Structured Git diff parser for staged changes."""

from __future__ import annotations

import os
import re
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable


@dataclass
class DiffHunk:
    """A single unified diff hunk."""

    old_start: int
    old_count: int
    new_start: int
    new_count: int
    header: str = ""
    added_lines: list[str] = field(default_factory=list)
    removed_lines: list[str] = field(default_factory=list)


@dataclass
class FileDiff:
    """Structured representation of changes to a single file."""

    path: str
    status: str = "M"  # A, M, D, R
    old_path: str | None = None
    extension: str = ""
    is_binary: bool = False
    hunks: list[DiffHunk] = field(default_factory=list)
    added_lines: list[str] = field(default_factory=list)
    removed_lines: list[str] = field(default_factory=list)
    lines_added: int = 0
    lines_removed: int = 0
    symbols: list[str] = field(default_factory=list)
    routes: list[str] = field(default_factory=list)
    components: list[str] = field(default_factory=list)

    def __post_init__(self) -> None:
        self.path = normalize_path(self.path)
        if self.old_path is not None:
            self.old_path = normalize_path(self.old_path)
        if not self.extension:
            self.extension = Path(self.path).suffix.lower()


@dataclass
class ParsedDiff:
    """Structured representation of an entire Git diff."""

    files: list[FileDiff] = field(default_factory=list)
    raw_diff: str = ""

    @property
    def is_empty(self) -> bool:
        return len(self.files) == 0

    @property
    def total_added(self) -> int:
        return sum(f.lines_added for f in self.files)

    @property
    def total_removed(self) -> int:
        return sum(f.lines_removed for f in self.files)

    @property
    def file_paths(self) -> list[str]:
        return [f.path for f in self.files]

    @property
    def all_symbols(self) -> list[str]:
        seen: set[str] = set()
        result: list[str] = []
        for f in self.files:
            for sym in f.symbols:
                if sym not in seen:
                    seen.add(sym)
                    result.append(sym)
        return result


_DIFF_HEADER_RE = re.compile(
    r'^diff --git (?:"?a/(.+?)"?|a/(\S+)) (?:"?b/(.+?)"?|b/(\S+))$'
)
_HUNK_HEADER_RE = re.compile(
    r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@(?:\s*(.*))?$"
)

# Symbol extraction patterns across common languages
_PY_DEF_RE = re.compile(r"^\s*(?:async\s+)?def\s+([A-Za-z_][A-Za-z0-9_]*)\s*\(")
_PY_CLASS_RE = re.compile(r"^\s*class\s+([A-Za-z_][A-Za-z0-9_]*)\b")
_JS_FUNC_RE = re.compile(
    r"^\s*(?:export\s+(?:default\s+)?)?(?:async\s+)?function\s+([A-Za-z_$][A-Za-z0-9_$]*)\s*\("
)
_JS_CLASS_RE = re.compile(
    r"^\s*(?:export\s+(?:default\s+)?)?(?:abstract\s+)?(?:class|interface|type)\s+([A-Za-z_$][A-Za-z0-9_$]*)\b"
)
_JS_ARROW_RE = re.compile(
    r"^\s*(?:export\s+(?:default\s+)?)?(?:const|let|var)\s+([A-Za-z_$][A-Za-z0-9_$]*)\s*=\s*(?:async\s+)?(?:\([^)]*\)|[A-Za-z_$][A-Za-z0-9_$]*)\s*=>"
)
_GO_FUNC_RE = re.compile(
    r"^\s*func\s+(?:\([^)]+\)\s*)?([A-Za-z_][A-Za-z0-9_]*)\s*\("
)
_RUST_ITEM_RE = re.compile(
    r"^\s*(?:pub\s+)?(?:async\s+)?(?:fn|struct|enum|trait)\s+([A-Za-z_][A-Za-z0-9_]*)\b"
)
_JAVA_CLASS_RE = re.compile(
    r"^\s*(?:public|private|protected)?\s*(?:static\s+)?(?:abstract\s+)?(?:class|interface|enum|record)\s+([A-Za-z_][A-Za-z0-9_]*)\b"
)

# Route patterns (Flask, FastAPI, Express, Next/Remix, Go)
_ROUTE_PATTERNS = [
    re.compile(
        r"""@(?:app|router|bp|blueprint)\.(?:route|get|post|put|delete|patch)\(\s*['"]([^'"]+)['"]"""
    ),
    re.compile(
        r"""\b(?:app|router)\.(?:get|post|put|delete|patch|use)\(\s*['"]([^'"]+)['"]"""
    ),
    re.compile(r"""@(?:Get|Post|Put|Delete|Patch)Mapping\(\s*['"]([^'"]+)['"]"""),
]

_MD_HEADING_RE = re.compile(r"^#{1,3}\s+(.+?)\s*$")
_UI_EXTENSIONS = {".jsx", ".tsx", ".vue", ".svelte"}
_IGNORED_SYMBOLS = {
    "__init__",
    "__str__",
    "__repr__",
    "__post_init__",
    "constructor",
    "render",
    "main",
    "setup",
    "setUp",
    "tearDown",
}


def normalize_path(path: str) -> str:
    """Normalize a Git/OS path to POSIX forward slashes without a/ or b/ prefixes."""
    cleaned = path.strip()
    if len(cleaned) >= 2 and cleaned[0] == '"' and cleaned[-1] == '"':
        cleaned = cleaned[1:-1]
        # Decode common git octal/escape sequences if present
        cleaned = cleaned.replace("\\\\", "\\").replace('\\"', '"')
    cleaned = cleaned.replace("\\", "/")
    if cleaned.startswith("a/") or cleaned.startswith("b/"):
        cleaned = cleaned[2:]
    return cleaned


def _dedupe_preserve_order(items: Iterable[str]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for item in items:
        if item and item not in seen:
            seen.add(item)
            out.append(item)
    return out


def extract_symbols_from_lines(
    lines: list[str],
    extension: str,
    hunk_headers: list[str] | None = None,
) -> tuple[list[str], list[str], list[str]]:
    """Extract (symbols, routes, components) from diff lines and hunk headers."""
    symbols: list[str] = []
    routes: list[str] = []
    components: list[str] = []

    ext = extension.lower()
    is_ui_ext = ext in _UI_EXTENSIONS
    is_md = ext in {".md", ".rst", ".adoc"}

    for line in lines:
        if is_md:
            m = _MD_HEADING_RE.match(line.strip())
            if m:
                heading = m.group(1).strip(" #`*")
                if heading and len(heading) <= 60:
                    symbols.append(heading)
            continue

        # Routes
        for rpat in _ROUTE_PATTERNS:
            rm = rpat.search(line)
            if rm:
                routes.append(rm.group(1))

        # Language symbols
        matched_sym: str | None = None
        if ext == ".py":
            m = _PY_DEF_RE.match(line) or _PY_CLASS_RE.match(line)
            if m:
                matched_sym = m.group(1)
        elif ext in {".js", ".ts", ".jsx", ".tsx", ".mjs", ".cjs"}:
            m = (
                _JS_FUNC_RE.match(line)
                or _JS_CLASS_RE.match(line)
                or _JS_ARROW_RE.match(line)
            )
            if m:
                matched_sym = m.group(1)
        elif ext == ".go":
            m = _GO_FUNC_RE.match(line)
            if m:
                matched_sym = m.group(1)
        elif ext == ".rs":
            m = _RUST_ITEM_RE.match(line)
            if m:
                matched_sym = m.group(1)
        elif ext in {".java", ".kt", ".cs", ".cpp", ".cc", ".hpp"}:
            m = _JAVA_CLASS_RE.match(line)
            if m:
                matched_sym = m.group(1)
        else:
            # Generic fallback
            m = (
                _PY_DEF_RE.match(line)
                or _PY_CLASS_RE.match(line)
                or _JS_FUNC_RE.match(line)
                or _JS_CLASS_RE.match(line)
            )
            if m:
                matched_sym = m.group(1)

        if matched_sym and matched_sym not in _IGNORED_SYMBOLS:
            symbols.append(matched_sym)
            if is_ui_ext and matched_sym[0].isupper():
                components.append(matched_sym)

    # Also inspect hunk context headers (e.g., `@@ ... @@ def handle_timeout(...)`)
    if hunk_headers and not is_md:
        for header in hunk_headers:
            for pat in (_PY_DEF_RE, _PY_CLASS_RE, _JS_FUNC_RE, _JS_CLASS_RE, _GO_FUNC_RE):
                m = pat.match(header.strip())
                if m and m.group(1) not in _IGNORED_SYMBOLS:
                    symbols.append(m.group(1))
                    if is_ui_ext and m.group(1)[0].isupper():
                        components.append(m.group(1))
                    break

    return (
        _dedupe_preserve_order(symbols),
        _dedupe_preserve_order(routes),
        _dedupe_preserve_order(components),
    )


def parse_name_status(name_status_text: str) -> dict[str, tuple[str, str | None]]:
    """Parse `git diff --cached --name-status` output.

    Returns mapping of normalized path -> (status_letter, old_path_or_None).
    """
    mapping: dict[str, tuple[str, str | None]] = {}
    if not name_status_text:
        return mapping

    for raw_line in name_status_text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        parts = line.split("\t")
        if len(parts) < 2:
            continue
        code = parts[0].strip()
        if code.startswith("R") and len(parts) >= 3:
            old_p = normalize_path(parts[1])
            new_p = normalize_path(parts[2])
            mapping[new_p] = ("R", old_p)
        elif code.startswith("C") and len(parts) >= 3:
            new_p = normalize_path(parts[2])
            mapping[new_p] = ("A", None)
        else:
            status = code[0] if code else "M"
            if status not in {"A", "M", "D", "R"}:
                status = "M"
            path = normalize_path(parts[1])
            mapping[path] = (status, None)
    return mapping


def _parse_diff_header_paths(line: str) -> tuple[str, str]:
    """Extract (old_path, new_path) from a `diff --git` header line."""
    m = _DIFF_HEADER_RE.match(line)
    if m:
        old_p = m.group(1) or m.group(2) or ""
        new_p = m.group(3) or m.group(4) or ""
        return normalize_path(old_p), normalize_path(new_p)

    # Fallback split for unusual paths
    rest = line[len("diff --git ") :].strip()
    if " b/" in rest:
        left, right = rest.split(" b/", 1)
        return normalize_path(left), normalize_path(right)
    parts = rest.split()
    if len(parts) >= 2:
        return normalize_path(parts[0]), normalize_path(parts[-1])
    return normalize_path(rest), normalize_path(rest)


def parse_diff(
    diff_text: str,
    name_status_text: str | None = None,
) -> ParsedDiff:
    """Parse unified `git diff` text into a structured ParsedDiff."""
    name_status_map = parse_name_status(name_status_text or "")
    files: list[FileDiff] = []
    current_file: FileDiff | None = None
    current_hunk: DiffHunk | None = None

    def _finalize_file(fdiff: FileDiff) -> None:
        fdiff.lines_added = len(fdiff.added_lines)
        fdiff.lines_removed = len(fdiff.removed_lines)
        hunk_headers = [h.header for h in fdiff.hunks if h.header]
        # Prefer added lines for symbols, fall back to removed lines for deletions
        source_lines = fdiff.added_lines if fdiff.added_lines else fdiff.removed_lines
        syms, routes, comps = extract_symbols_from_lines(
            source_lines, fdiff.extension, hunk_headers=hunk_headers
        )
        fdiff.symbols = syms
        fdiff.routes = routes
        fdiff.components = comps

    for raw_line in (diff_text or "").splitlines():
        if raw_line.startswith("diff --git "):
            if current_file is not None:
                _finalize_file(current_file)
                files.append(current_file)
            old_p, new_p = _parse_diff_header_paths(raw_line)
            current_file = FileDiff(
                path=new_p or old_p,
                old_path=old_p if old_p and old_p != new_p else None,
            )
            current_hunk = None
            continue

        if current_file is None:
            continue

        if raw_line.startswith("new file mode "):
            current_file.status = "A"
            continue
        if raw_line.startswith("deleted file mode "):
            current_file.status = "D"
            continue
        if raw_line.startswith("rename from "):
            current_file.status = "R"
            current_file.old_path = normalize_path(raw_line[len("rename from ") :])
            continue
        if raw_line.startswith("rename to "):
            current_file.status = "R"
            current_file.path = normalize_path(raw_line[len("rename to ") :])
            current_file.extension = Path(current_file.path).suffix.lower()
            continue
        if raw_line.startswith("Binary files ") or raw_line.startswith("GIT binary patch"):
            current_file.is_binary = True
            continue
        if raw_line.startswith("--- ") or raw_line.startswith("+++ "):
            if raw_line == "--- /dev/null":
                current_file.status = "A"
            elif raw_line == "+++ /dev/null":
                current_file.status = "D"
            continue

        hunk_match = _HUNK_HEADER_RE.match(raw_line)
        if hunk_match:
            old_start = int(hunk_match.group(1))
            old_count = int(hunk_match.group(2)) if hunk_match.group(2) is not None else 1
            new_start = int(hunk_match.group(3))
            new_count = int(hunk_match.group(4)) if hunk_match.group(4) is not None else 1
            header = (hunk_match.group(5) or "").strip()
            current_hunk = DiffHunk(
                old_start=old_start,
                old_count=old_count,
                new_start=new_start,
                new_count=new_count,
                header=header,
            )
            current_file.hunks.append(current_hunk)
            continue

        if current_hunk is not None:
            if raw_line.startswith("+"):
                line_content = raw_line[1:]
                current_hunk.added_lines.append(line_content)
                current_file.added_lines.append(line_content)
            elif raw_line.startswith("-"):
                line_content = raw_line[1:]
                current_hunk.removed_lines.append(line_content)
                current_file.removed_lines.append(line_content)

    if current_file is not None:
        _finalize_file(current_file)
        files.append(current_file)

    # Reconcile with name-status metadata (captures empty files, pure renames, etc.)
    by_path = {f.path: f for f in files}
    for path, (status, old_path) in name_status_map.items():
        if path in by_path:
            existing = by_path[path]
            existing.status = status
            if old_path:
                existing.old_path = old_path
        else:
            fdiff = FileDiff(path=path, status=status, old_path=old_path)
            files.append(fdiff)
            by_path[path] = fdiff

    return ParsedDiff(files=files, raw_diff=diff_text or "")


def get_staged_diff(repo_root: Path | None = None) -> tuple[str, str]:
    """Return `(diff_text, name_status_text)` for staged changes in the git repo."""
    cwd = str(repo_root) if repo_root is not None else os.getcwd()
    env = os.environ.copy()
    env.setdefault("GIT_PAGER", "cat")

    diff_proc = subprocess.run(
        ["git", "diff", "--cached", "--no-color", "--find-renames"],
        cwd=cwd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=env,
        check=False,
    )
    status_proc = subprocess.run(
        ["git", "diff", "--cached", "--name-status", "--find-renames"],
        cwd=cwd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=env,
        check=False,
    )
    return diff_proc.stdout or "", status_proc.stdout or ""
