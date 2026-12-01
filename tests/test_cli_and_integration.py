"""CLI subcommand tests and end-to-end Git hook integration tests."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from whackiest.config import VALID_PREFIXES, load_config

REPO_ROOT = Path(__file__).resolve().parent.parent


def _run_cli(args: list[str], cwd: Path | None = None, env_extra: dict[str, str] | None = None):
    env = os.environ.copy()
    env["PYTHONPATH"] = str(REPO_ROOT) + (
        os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else ""
    )
    env["WHACKIEST_NO_LLM"] = "1"
    if env_extra:
        env.update(env_extra)
    return subprocess.run(
        [sys.executable, "-m", "whackiest", *args],
        cwd=str(cwd or REPO_ROOT),
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )


def _git(args: list[str], cwd: Path, env_extra: dict[str, str] | None = None):
    env = os.environ.copy()
    env["WHACKIEST_NO_LLM"] = "1"
    env["WHACKIEST_NON_INTERACTIVE"] = "1"
    if env_extra:
        env.update(env_extra)
    return subprocess.run(
        ["git", *args],
        cwd=str(cwd),
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )


class TestCLIAndIntegration(unittest.TestCase):
    """Test CLI commands and full Git commit lifecycle with installed hooks."""

    def test_cli_categories(self) -> None:
        proc = _run_cli(["categories"])
        self.assertEqual(proc.returncode, 0, proc.stderr)
        for prefix in VALID_PREFIXES:
            self.assertIn(prefix, proc.stdout)

    def test_cli_validate(self) -> None:
        ok = _run_cli(["validate", "whack: add google login"])
        self.assertEqual(ok.returncode, 0, ok.stderr)
        self.assertIn("VALID", ok.stdout)

        bad = _run_cli(["validate", "feat: wrong prefix"])
        self.assertNotEqual(bad.returncode, 0)
        self.assertIn("INVALID", bad.stderr)

    def test_cli_readme_dry_run(self) -> None:
        proc = _run_cli(["readme", "--dry-run", "--no-llm", "--repo", str(REPO_ROOT)])
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("whackiest", proc.stdout.lower())
        self.assertIn("## ", proc.stdout)

    def test_end_to_end_git_hooks_lifecycle(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            # Initialize temporary git repo
            self.assertEqual(_git(["init", "-b", "main"], repo).returncode, 0)
            self.assertEqual(_git(["config", "user.name", "Test User"], repo).returncode, 0)
            self.assertEqual(_git(["config", "user.email", "test@example.com"], repo).returncode, 0)

            # Install hooks via CLI
            inst = _run_cli(["install", "--repo", str(repo)])
            self.assertEqual(inst.returncode, 0, inst.stderr)
            for hook_name in ("pre-commit", "prepare-commit-msg", "commit-msg"):
                self.assertTrue((repo / ".git" / "hooks" / hook_name).is_file())

            # Stage a new test file -> should classify as `checkpoint`
            test_file = repo / "tests" / "test_math.py"
            test_file.parent.mkdir(parents=True, exist_ok=True)
            test_file.write_text(
                "import unittest\n\n"
                "class TestMath(unittest.TestCase):\n"
                "    def test_addition(self):\n"
                "        self.assertEqual(1 + 1, 2)\n",
                encoding="utf-8",
            )
            self.assertEqual(_git(["add", "tests/test_math.py"], repo).returncode, 0)

            # Verify `whackiest classify --json --no-llm`
            cls_proc = _run_cli(["classify", "--json", "--no-llm", "--repo", str(repo)])
            self.assertEqual(cls_proc.returncode, 0, cls_proc.stderr)
            payload = json.loads(cls_proc.stdout)
            self.assertEqual(payload["primary_prefix"], "checkpoint")
            self.assertTrue(payload["suggested_message"].startswith("checkpoint: "))

            # 1) Attempting to commit with an invalid explicit -m should be REJECTED by commit-msg hook
            bad_commit = _git(["commit", "-m", "bad commit message without prefix"], repo)
            self.assertNotEqual(
                bad_commit.returncode,
                0,
                f"Expected invalid commit message to be rejected.\nstdout={bad_commit.stdout}\nstderr={bad_commit.stderr}",
            )

            # 2) Committing without -m (using no-op editor) should auto-inject generated message
            # via pre-commit (non-interactive) + prepare-commit-msg + commit-msg!
            ok_commit = _git(
                ["commit"],
                repo,
                env_extra={
                    "GIT_EDITOR": "true",
                    "WHACKIEST_NON_INTERACTIVE": "1",
                },
            )
            self.assertEqual(
                ok_commit.returncode,
                0,
                f"Expected auto-generated commit to succeed.\nstdout={ok_commit.stdout}\nstderr={ok_commit.stderr}",
            )

            log = _git(["log", "-1", "--pretty=%s"], repo)
            self.assertEqual(log.returncode, 0)
            committed_subject = log.stdout.strip()
            self.assertTrue(
                committed_subject.startswith("checkpoint: "),
                f"Expected committed subject to start with 'checkpoint: ', got: {committed_subject!r}",
            )

    def test_load_config_reads_dotenv_gemini_key(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            (repo / ".env").write_text(
                "# Local secrets\nGEMINI_API_KEY=\"test-gemini-key\"\n",
                encoding="utf-8",
            )
            saved = {k: os.environ.pop(k, None) for k in ("GEMINI_API_KEY", "OPENAI_API_KEY", "ANTHROPIC_API_KEY", "WHACKIEST_LLM_PROVIDER", "WHACKIEST_LLM_API_KEY", "WHACKIEST_NO_LLM")}
            try:
                cfg = load_config(repo)
                self.assertEqual(cfg.llm_provider, "gemini")
                self.assertEqual(cfg.llm_api_key, "test-gemini-key")
                self.assertEqual(cfg.llm_model, "gemini-2.0-flash")
            finally:
                for k, v in saved.items():
                    if v is not None:
                        os.environ[k] = v


if __name__ == "__main__":
    unittest.main()
