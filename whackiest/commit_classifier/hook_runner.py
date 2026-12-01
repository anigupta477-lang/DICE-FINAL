"""Git hook installer and runtime for pre-commit, prepare-commit-msg, and commit-msg."""

from __future__ import annotations

import os
import shutil
import stat
import subprocess
import sys
from pathlib import Path
from typing import TextIO

from whackiest.commit_classifier.classifier import (
    ClassificationResult,
    classify_diff,
    classify_staged,
)
from whackiest.commit_classifier.diff_parser import get_staged_diff, parse_diff
from whackiest.commit_classifier.message_generator import (
    generate_commit_message,
    validate_commit_message,
)

try:
    from whackiest.config import CATEGORIES, VALID_PREFIXES
except ImportError:  # pragma: no cover - standalone fallback
    CATEGORIES = {}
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

HOOK_MARKER = "# whackiest-managed-hook"
PENDING_MSG_FILENAME = "WHACKIEST_COMMIT_MSG"
MANAGED_HOOKS = ("pre-commit", "prepare-commit-msg", "commit-msg")


def _get_git_dir(repo_root: Path | None = None) -> Path:
    """Resolve the `.git` directory for the target repository."""
    cwd = Path(repo_root).resolve() if repo_root is not None else Path.cwd()
    proc = subprocess.run(
        ["git", "rev-parse", "--git-dir"],
        cwd=str(cwd),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    if proc.returncode == 0 and proc.stdout.strip():
        git_dir = Path(proc.stdout.strip())
        if not git_dir.is_absolute():
            git_dir = (cwd / git_dir).resolve()
        return git_dir
    return cwd / ".git"


def _get_hooks_dir(repo_root: Path | None = None) -> Path:
    """Resolve the `.git/hooks` directory for the target repository."""
    cwd = Path(repo_root).resolve() if repo_root is not None else Path.cwd()
    proc = subprocess.run(
        ["git", "rev-parse", "--git-path", "hooks"],
        cwd=str(cwd),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    if proc.returncode == 0 and proc.stdout.strip():
        hooks_dir = Path(proc.stdout.strip())
        if not hooks_dir.is_absolute():
            hooks_dir = (cwd / hooks_dir).resolve()
        return hooks_dir
    return _get_git_dir(cwd) / "hooks"


def _render_hook_script(hook_name: str, package_root: Path, python_exe: str) -> str:
    """Render a cross-platform POSIX sh hook script (works in Git Bash, macOS, Linux)."""
    pkg_posix = package_root.resolve().as_posix()
    py_posix = Path(python_exe).resolve().as_posix() if python_exe else ""

    return (
        "#!/usr/bin/env sh\n"
        f"{HOOK_MARKER}\n"
        f"# Installed by wHACKiest for Git hook: {hook_name}\n"
        "\n"
        f'WHACKIEST_PKG_ROOT="{pkg_posix}"\n'
        f'WHACKIEST_DEFAULT_PY="{py_posix}"\n'
        "\n"
        'if [ -n "$WHACKIEST_PKG_ROOT" ] && [ -d "$WHACKIEST_PKG_ROOT" ]; then\n'
        '  if [ -n "$PYTHONPATH" ]; then\n'
        '    case "$(uname -s 2>/dev/null || echo unknown)" in\n'
        '      MINGW*|MSYS*|CYGWIN*) PYTHONPATH="$WHACKIEST_PKG_ROOT;$PYTHONPATH" ;;\n'
        '      *) PYTHONPATH="$WHACKIEST_PKG_ROOT:$PYTHONPATH" ;;\n'
        "    esac\n"
        "  else\n"
        '    PYTHONPATH="$WHACKIEST_PKG_ROOT"\n'
        "  fi\n"
        "  export PYTHONPATH\n"
        "fi\n"
        "\n"
        'if [ -n "$WHACKIEST_PYTHON" ] && [ -x "$WHACKIEST_PYTHON" ]; then\n'
        '  PYTHON_BIN="$WHACKIEST_PYTHON"\n'
        'elif [ -n "$WHACKIEST_DEFAULT_PY" ] && [ -x "$WHACKIEST_DEFAULT_PY" ]; then\n'
        '  PYTHON_BIN="$WHACKIEST_DEFAULT_PY"\n'
        "elif command -v python3 >/dev/null 2>&1; then\n"
        '  PYTHON_BIN="python3"\n'
        "elif command -v python >/dev/null 2>&1; then\n"
        '  PYTHON_BIN="python"\n'
        "else\n"
        '  echo "[wHACKiest] Error: Python interpreter not found in PATH." >&2\n'
        "  exit 1\n"
        "fi\n"
        "\n"
        f'exec "$PYTHON_BIN" -m whackiest.commit_classifier.hook_runner {hook_name} "$@"\n'
    )


def install_hooks(
    repo_root: Path | None = None,
    force: bool = False,
) -> list[Path]:
    """Install wHACKiest Git hooks into `.git/hooks/`.

    Backs up existing non-wHACKiest hooks unless `force=True`.
    Returns the list of installed hook file paths.
    """
    hooks_dir = _get_hooks_dir(repo_root)
    hooks_dir.mkdir(parents=True, exist_ok=True)

    # Package root is the directory containing the `whackiest/` package
    package_root = Path(__file__).resolve().parent.parent.parent
    python_exe = sys.executable or ""

    installed: list[Path] = []
    for hook_name in MANAGED_HOOKS:
        target = hooks_dir / hook_name
        if target.exists() and not force:
            existing_text = target.read_text(encoding="utf-8", errors="replace")
            if HOOK_MARKER not in existing_text:
                backup = hooks_dir / f"{hook_name}.backup"
                idx = 1
                while backup.exists():
                    backup = hooks_dir / f"{hook_name}.backup.{idx}"
                    idx += 1
                shutil.copy2(target, backup)

        script = _render_hook_script(hook_name, package_root, python_exe)
        # Always write with LF line endings so Git Bash / POSIX sh never fails on \r
        with target.open("w", encoding="utf-8", newline="\n") as fh:
            fh.write(script)

        try:
            current_mode = target.stat().st_mode
            target.chmod(current_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
        except OSError:
            pass

        installed.append(target)

    return installed


def _is_non_interactive() -> bool:
    if os.environ.get("WHACKIEST_NON_INTERACTIVE", "").strip().lower() in {"1", "true", "yes"}:
        return True
    if os.environ.get("CI", "").strip().lower() in {"1", "true", "yes"}:
        return True
    return False


def _open_tty() -> TextIO | None:
    """Open the controlling terminal for interactive prompts, or return None."""
    if sys.stdin is not None and sys.stdin.isatty():
        return sys.stdin
    tty_path = "CONIN$" if os.name == "nt" else "/dev/tty"
    try:
        return open(tty_path, "r", encoding="utf-8", errors="replace")
    except OSError:
        return None


def _print_classification_summary(result: ClassificationResult) -> None:
    """Print a clean, readable classification summary to stderr/stdout."""
    out = sys.stdout
    pct = int(round(result.confidence * 100))
    info = CATEGORIES.get(result.primary_prefix)
    purpose = getattr(info, "purpose", "") if info else ""
    purpose_suffix = f" ({purpose})" if purpose else ""

    out.write("\n" + "=" * 64 + "\n")
    out.write("  wHACKiest Intelligent Commit Classifier\n")
    out.write("=" * 64 + "\n")
    out.write(f"  Category   : {result.primary_prefix}{purpose_suffix}\n")
    out.write(f"  Confidence : {pct}%\n")

    top_scores = sorted(
        ((k, v) for k, v in result.scores.items() if v > 0),
        key=lambda kv: kv[1],
        reverse=True,
    )[:4]
    if top_scores:
        breakdown = ", ".join(f"{k}: {int(round(v * 100))}%" for k, v in top_scores)
        out.write(f"  Breakdown  : {breakdown}\n")

    primary_reasons = result.reasons.get(result.primary_prefix, [])
    if primary_reasons:
        out.write("  Signals    :\n")
        for r in primary_reasons[:3]:
            out.write(f"    - {r}\n")

    if result.is_ambiguous:
        out.write("  [!] Ambiguous classification: top categories are close.\n")

    if result.is_multi_category:
        sec = ", ".join(result.secondary_prefixes) or "multiple"
        out.write(f"  [!] Multi-category changes detected (also: {sec}).\n")
        if result.split_recommendation:
            out.write(f"  Tip        : {result.split_recommendation}\n")

    out.write("-" * 64 + "\n")
    out.write(f"  Suggested  : {result.suggested_message}\n")

    if result.alternatives:
        out.write("  Alternatives:\n")
        for idx, (pref, msg) in enumerate(result.alternatives, start=1):
            out.write(f"    {idx}. [{pref}] {msg}\n")
    out.write("=" * 64 + "\n")
    out.flush()


def _should_use_llm(explicit: bool | None) -> bool:
    if explicit is not None:
        return explicit
    return os.environ.get("WHACKIEST_NO_LLM", "").strip().lower() not in {"1", "true", "yes"}


def run_pre_commit(
    repo_root: Path | None = None,
    use_llm: bool | None = None,
) -> int:
    """Execute the wHACKiest pre-commit classification and interactive review."""
    diff_text, name_status_text = get_staged_diff(repo_root=repo_root)
    parsed = parse_diff(diff_text, name_status_text=name_status_text)
    if parsed.is_empty:
        return 0

    result = classify_diff(
        diff_text,
        use_llm=_should_use_llm(use_llm),
        name_status_text=name_status_text,
        repo_root=repo_root,
    )
    _print_classification_summary(result)

    pending_file = _get_git_dir(repo_root) / PENDING_MSG_FILENAME
    current_message = result.suggested_message

    if _is_non_interactive():
        pending_file.write_text(current_message + "\n", encoding="utf-8")
        print(f"[wHACKiest] Non-interactive mode: approved '{current_message}'")
        return 0

    tty = _open_tty()
    if tty is None:
        pending_file.write_text(current_message + "\n", encoding="utf-8")
        print(f"[wHACKiest] No TTY detected: approved '{current_message}'")
        return 0

    close_tty = tty is not sys.stdin
    try:
        while True:
            sys.stdout.write(
                "\nAction: [a] Approve | [e] Edit | [c] Change category | [q] Abort (default: a): "
            )
            sys.stdout.flush()
            choice_raw = tty.readline()
            if not choice_raw:
                # EOF -> approve current message
                pending_file.write_text(current_message + "\n", encoding="utf-8")
                return 0
            choice = choice_raw.strip().lower()

            if choice in {"", "a", "approve", "y", "yes"}:
                pending_file.write_text(current_message + "\n", encoding="utf-8")
                print(f"[wHACKiest] Approved: {current_message}")
                return 0

            if choice in {"q", "quit", "abort"}:
                if pending_file.exists():
                    pending_file.unlink(missing_ok=True)
                print("[wHACKiest] Commit aborted by user.")
                return 1

            if choice in {"e", "edit"}:
                sys.stdout.write("Enter commit message (<prefix>: <description>): ")
                sys.stdout.flush()
                edited = tty.readline().strip()
                valid, msg = validate_commit_message(edited)
                if valid:
                    current_message = edited
                    pending_file.write_text(current_message + "\n", encoding="utf-8")
                    print(f"[wHACKiest] Saved edited message: {current_message}")
                    return 0
                print(f"[wHACKiest] Invalid message: {msg}")
                continue

            if choice in {"c", "change", "category"}:
                print("\nAvailable wHACKiest categories:")
                for idx, pref in enumerate(VALID_PREFIXES, start=1):
                    info = CATEGORIES.get(pref)
                    purpose = getattr(info, "purpose", "") if info else ""
                    print(f"  {idx}. {pref:<12} {purpose}")
                sys.stdout.write("Choose category (number or prefix name): ")
                sys.stdout.flush()
                sel = tty.readline().strip().lower()
                chosen_prefix: str | None = None
                if sel.isdigit():
                    num = int(sel)
                    if 1 <= num <= len(VALID_PREFIXES):
                        chosen_prefix = VALID_PREFIXES[num - 1]
                elif sel in VALID_PREFIXES:
                    chosen_prefix = sel

                if chosen_prefix is None:
                    print(f"[wHACKiest] Unknown selection '{sel}'. Try again.")
                    continue

                # Check if an alternative message was already computed for this prefix
                alt_map = dict(result.alternatives)
                current_message = alt_map.get(
                    chosen_prefix,
                    generate_commit_message(parsed, chosen_prefix),
                )
                print(f"[wHACKiest] Updated suggestion: {current_message}")
                continue

            print(f"[wHACKiest] Unrecognized option '{choice}'. Choose a, e, c, or q.")
    finally:
        if close_tty:
            tty.close()


def _has_meaningful_message(text: str) -> bool:
    for line in text.splitlines():
        stripped = line.strip()
        if stripped and not stripped.startswith("#"):
            return True
    return False


def run_prepare_commit_msg(
    msg_file: Path,
    source: str = "",
    sha: str = "",
    repo_root: Path | None = None,
) -> int:
    """Inject the approved wHACKiest commit message into Git's commit message file."""
    del sha  # unused but part of Git's prepare-commit-msg signature
    pending_file = _get_git_dir(repo_root) / PENDING_MSG_FILENAME

    # Never clobber merge, squash, amend, or explicit `-m` messages
    if source in {"merge", "squash", "commit", "message"}:
        if pending_file.exists():
            pending_file.unlink(missing_ok=True)
        return 0

    suggested: str | None = None
    if pending_file.exists():
        suggested = pending_file.read_text(encoding="utf-8", errors="replace").strip()
        pending_file.unlink(missing_ok=True)

    existing = msg_file.read_text(encoding="utf-8", errors="replace") if msg_file.exists() else ""

    if not suggested and not _has_meaningful_message(existing):
        result = classify_staged(repo_root=repo_root, use_llm=_should_use_llm(None))
        if result.confidence > 0:
            suggested = result.suggested_message

    if suggested and not _has_meaningful_message(existing):
        new_content = f"{suggested}\n\n{existing}" if existing else f"{suggested}\n"
        msg_file.write_text(new_content, encoding="utf-8")

    return 0


def run_commit_msg(msg_file: Path) -> int:
    """Validate the final commit message against the wHACKiest format."""
    if not msg_file.exists():
        print(f"[wHACKiest] Commit message file not found: {msg_file}", file=sys.stderr)
        return 1

    content = msg_file.read_text(encoding="utf-8", errors="replace")
    valid, reason = validate_commit_message(content)
    if valid:
        return 0

    print("\n" + "!" * 64, file=sys.stderr)
    print("  wHACKiest Commit Message Validation Failed", file=sys.stderr)
    print("!" * 64, file=sys.stderr)
    print(f"  Error: {reason}\n", file=sys.stderr)
    print("  Expected format: <prefix>: <concise description>", file=sys.stderr)
    print("  Valid prefixes :", file=sys.stderr)
    for pref in VALID_PREFIXES:
        info = CATEGORIES.get(pref)
        purpose = getattr(info, "purpose", "") if info else ""
        print(f"    - {pref:<12} {purpose}", file=sys.stderr)
    print("\n  Example: whack: add google login", file=sys.stderr)
    print("!" * 64 + "\n", file=sys.stderr)
    return 1


def main(argv: list[str] | None = None) -> int:
    """CLI entry point invoked by Git hooks and pre-commit framework."""
    args = list(sys.argv[1:] if argv is None else argv)
    if not args:
        print("Usage: python -m whackiest.commit_classifier.hook_runner <pre-commit|prepare-commit-msg|commit-msg> [args...]", file=sys.stderr)
        return 2

    hook = args[0]
    rest = args[1:]

    if hook == "pre-commit":
        return run_pre_commit()
    if hook == "prepare-commit-msg":
        if not rest:
            print("[wHACKiest] Missing commit message file path.", file=sys.stderr)
            return 2
        msg_path = Path(rest[0])
        source = rest[1] if len(rest) > 1 else ""
        sha = rest[2] if len(rest) > 2 else ""
        return run_prepare_commit_msg(msg_path, source=source, sha=sha)
    if hook == "commit-msg":
        if not rest:
            print("[wHACKiest] Missing commit message file path.", file=sys.stderr)
            return 2
        return run_commit_msg(Path(rest[0]))

    print(f"[wHACKiest] Unknown hook command: {hook}", file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
