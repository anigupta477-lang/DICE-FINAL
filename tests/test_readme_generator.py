"""Tests for the personalized README generator across 4 project domains."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from whackiest.readme_generator import analyze_repository, generate_readme


def _write_files(root: Path, files: dict[str, str]) -> None:
    for rel, content in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")


class TestReadmeGenerator(unittest.TestCase):
    """Verify domain classification, tailored sections, and README preservation."""

    def test_ai_ml_project_fixture(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write_files(
                root,
                {
                    "PROBLEM_STATEMENT.md": (
                        "# MedScan Vision\n\n"
                        "Build a deep learning chest X-ray classifier using PyTorch "
                        "to detect pneumonia with high F1 score and ROC-AUC.\n"
                    ),
                    "requirements.txt": "torch==2.3.0\ntransformers==4.41.0\nscikit-learn==1.5.0\npandas==2.2.2\n",
                    "src/model.py": (
                        "import torch\n"
                        "import torch.nn as nn\n\n"
                        "class PneumoniaNet(nn.Module):\n"
                        "    def __init__(self):\n"
                        "        super().__init__()\n"
                        "        self.fc = nn.Linear(512, 2)\n"
                    ),
                    "src/train.py": (
                        "from sklearn.metrics import f1_score, roc_auc_score\n"
                        "def train_epoch(model, loader):\n"
                        "    accuracy = 0.94\n"
                        "    return accuracy\n"
                    ),
                    "data/chest_xray_manifest.csv": "image_id,label\nimg_001,1\nimg_002,0\n",
                    "notebooks/evaluation.ipynb": json.dumps(
                        {
                            "cells": [
                                {
                                    "cell_type": "code",
                                    "source": ["print('F1:', 0.93, 'ROC-AUC:', 0.97)\n"],
                                }
                            ],
                            "metadata": {},
                            "nbformat": 4,
                            "nbformat_minor": 5,
                        }
                    ),
                },
            )

            profile = analyze_repository(root)
            self.assertEqual(profile.primary_category, "ai_ml")

            result = generate_readme(root, use_llm=False, write=False)
            content = result.content
            lower = content.lower()
            # Must contain AI/ML domain-specific sections and concrete repo facts
            self.assertTrue(
                any(k in lower for k in ("model", "architecture", "dataset", "evaluation", "metric")),
                f"Expected AI/ML sections in README:\n{content}",
            )
            self.assertIn("torch", lower)
            self.assertNotIn("[insert", lower)
            self.assertNotIn("todo:", lower)

    def test_fintech_project_fixture(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write_files(
                root,
                {
                    "PROBLEM_STATEMENT.md": (
                        "# LedgerPulse\n\n"
                        "Real-time multi-currency payment ledger and fraud detection "
                        "engine with PCI-DSS compliance, KYC verification, and audit logs.\n"
                    ),
                    "pyproject.toml": (
                        "[project]\n"
                        'name = "ledgerpulse"\n'
                        'version = "0.1.0"\n'
                        'description = "Payment settlement and compliance ledger"\n'
                        'dependencies = ["fastapi", "stripe", "pydantic", "sqlalchemy"]\n'
                    ),
                    "src/payments/settlement.py": (
                        "import hmac\n"
                        "import hashlib\n"
                        "from fastapi import FastAPI\n\n"
                        "app = FastAPI()\n\n"
                        "@app.post('/api/v1/transfers')\n"
                        "def create_transfer(account_id: str, amount_cents: int, idempotency_key: str):\n"
                        "    return {'status': 'settled', 'kyc_verified': True}\n"
                    ),
                    "src/compliance/audit_log.py": (
                        "def record_audit_event(actor: str, ledger_entry_id: str) -> None:\n"
                        "    '''PCI-DSS immutable audit trail entry.'''\n"
                        "    pass\n"
                    ),
                    ".env.example": "STRIPE_SECRET_KEY=\nDATABASE_URL=\nENCRYPTION_KEY=\n",
                },
            )

            profile = analyze_repository(root)
            self.assertEqual(profile.primary_category, "fintech")

            result = generate_readme(root, use_llm=False, write=False)
            content = result.content
            lower = content.lower()
            self.assertTrue(
                any(k in lower for k in ("transaction", "payment", "security", "compliance", "ledger")),
                f"Expected fintech sections in README:\n{content}",
            )
            self.assertIn("Transaction Workflows", content)
            self.assertIn("Security & Compliance Considerations", content)
            self.assertIn("/api/v1/transfers", content)
            self.assertIn("Stripe", content)
            self.assertIn("HMAC", content)
            self.assertNotIn("[insert", lower)

    def test_web_app_project_fixture(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write_files(
                root,
                {
                    "PROBLEM_STATEMENT.md": (
                        "# EventSpark\n\n"
                        "A collaborative web application for campus hackathon scheduling, "
                        "interactive team formation, and live announcements.\n"
                    ),
                    "package.json": json.dumps(
                        {
                            "name": "eventspark-web",
                            "version": "1.0.0",
                            "description": "Collaborative hackathon scheduling web app",
                            "scripts": {
                                "dev": "vite",
                                "build": "vite build",
                                "preview": "vite preview",
                            },
                            "dependencies": {
                                "react": "^18.3.0",
                                "react-dom": "^18.3.0",
                                "react-router-dom": "^6.23.0",
                            },
                            "devDependencies": {
                                "vite": "^5.2.0",
                                "tailwindcss": "^3.4.0",
                            },
                        },
                        indent=2,
                    ),
                    "src/App.tsx": (
                        "import React from 'react';\n"
                        "export function App() {\n"
                        "  return <main><h1>EventSpark Dashboard</h1></main>;\n"
                        "}\n"
                    ),
                    "src/components/ScheduleBoard.tsx": (
                        "export function ScheduleBoard() { return <section>Schedule</section>; }\n"
                    ),
                    "index.html": "<!doctype html><html><body><div id='root'></div></body></html>\n",
                },
            )

            profile = analyze_repository(root)
            self.assertEqual(profile.primary_category, "web_app")

            result = generate_readme(root, use_llm=False, write=False)
            content = result.content
            lower = content.lower()
            self.assertTrue(
                any(k in lower for k in ("feature", "architecture", "install", "usage", "quick start")),
                f"Expected web app sections in README:\n{content}",
            )
            self.assertIn("react", lower)
            self.assertIn("npm run dev", lower)
            self.assertNotIn("[insert", lower)

    def test_dev_tool_project_fixture(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write_files(
                root,
                {
                    "PROBLEM_STATEMENT.md": (
                        "# LintGuard CLI\n\n"
                        "Developer CLI tool and Git pre-commit hook runner with a reusable "
                        "GitHub Action for enforcing repository hygiene.\n"
                    ),
                    "pyproject.toml": (
                        "[project]\n"
                        'name = "lintguard"\n'
                        'version = "1.0.0"\n'
                        'description = "CLI and Git hook toolkit for repository hygiene"\n'
                        "[project.scripts]\n"
                        'lintguard = "lintguard.cli:main"\n'
                    ),
                    "lintguard/cli.py": (
                        "import argparse\n\n"
                        "def build_parser():\n"
                        "    p = argparse.ArgumentParser(prog='lintguard')\n"
                        "    sub = p.add_subparsers(dest='cmd')\n"
                        "    sub.add_parser('check', help='Run checks')\n"
                        "    sub.add_parser('install', help='Install git hooks')\n"
                        "    return p\n"
                    ),
                    "hooks/pre-commit": "#!/bin/sh\necho running lintguard\n",
                    "action.yml": "name: LintGuard Action\ndescription: Run LintGuard\nruns:\n  using: composite\n",
                },
            )

            profile = analyze_repository(root)
            self.assertEqual(profile.primary_category, "dev_tool")

            result = generate_readme(root, use_llm=False, write=False)
            content = result.content
            lower = content.lower()
            self.assertTrue(
                any(k in lower for k in ("cli", "command", "installation", "integration", "hook")),
                f"Expected dev tool sections in README:\n{content}",
            )
            self.assertIn("lintguard", lower)
            self.assertNotIn("[insert", lower)

    def test_existing_readme_preservation_and_idempotency(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write_files(
                root,
                {
                    "pyproject.toml": (
                        "[project]\n"
                        'name = "preserve-demo"\n'
                        'version = "0.2.0"\n'
                        'description = "Demo CLI tool"\n'
                        "[project.scripts]\n"
                        'preserve-demo = "demo.cli:main"\n'
                    ),
                    "demo/cli.py": "import argparse\ndef main(): pass\n",
                    "README.md": (
                        "# Preserve Demo\n\n"
                        "<!-- whackiest:preserve:start -->\n"
                        "> Custom hackathon demo banner: Watch our live pitch at https://example.com/demo\n"
                        "<!-- whackiest:preserve:end -->\n\n"
                        "## Team\n\n"
                        "- Alice (Backend)\n"
                        "- Bob (ML)\n\n"
                        "## License\n\n"
                        "MIT License — Copyright (c) 2026 Team Preserve.\n"
                    ),
                },
            )

            first = generate_readme(root, use_llm=False, write=True)
            self.assertTrue(first.changed)
            self.assertIn("Custom hackathon demo banner: Watch our live pitch", first.content)
            self.assertIn("## Team", first.content)
            self.assertIn("- Alice (Backend)", first.content)
            self.assertIn("## License", first.content)
            self.assertIn("MIT License — Copyright (c) 2026 Team Preserve.", first.content)
            self.assertIn("Team", first.preserved_sections)
            self.assertIn("License", first.preserved_sections)

            # Second run must be idempotent (no diff, preserved blocks intact)
            second = generate_readme(root, use_llm=False, write=True)
            self.assertFalse(second.changed)
            self.assertEqual(first.content, second.content)


if __name__ == "__main__":
    unittest.main()
