"""Tests for commit diff classification, ambiguity/multi-category handling,
message generation, and commit message validation across all 9 wHACKiest prefixes.
"""

from __future__ import annotations

import unittest

from whackiest.commit_classifier import (
    classify_diff,
    parse_diff,
    validate_commit_message,
)
from whackiest.config import VALID_PREFIXES


class TestCommitClassifier(unittest.TestCase):
    """Test classification across all 9 wHACKiest categories."""

    def _classify(self, diff_text: str):
        return classify_diff(diff_text, use_llm=False)

    def test_whack_new_feature(self) -> None:
        diff = (
            "diff --git a/src/auth/google_oauth.py b/src/auth/google_oauth.py\n"
            "new file mode 100644\n"
            "--- /dev/null\n"
            "+++ b/src/auth/google_oauth.py\n"
            "@@ -0,0 +1,18 @@\n"
            "+from fastapi import APIRouter\n"
            "+router = APIRouter()\n"
            "+\n"
            "+@router.post('/api/auth/google')\n"
            "+def login_with_google(id_token: str) -> dict:\n"
            "+    '''Authenticate user via Google OAuth2 ID token.'''\n"
            "+    return {'provider': 'google', 'verified': True}\n"
        )
        res = self._classify(diff)
        self.assertEqual(res.primary_prefix, "whack")
        self.assertTrue(res.suggested_message.startswith("whack: "))
        self.assertLessEqual(len(res.suggested_message), 72)

    def test_unbreak_bug_fix(self) -> None:
        diff = (
            "diff --git a/src/api/client.py b/src/api/client.py\n"
            "--- a/src/api/client.py\n"
            "+++ b/src/api/client.py\n"
            "@@ -12,6 +12,13 @@ def fetch_profile(user_id: str | None):\n"
            "-    resp = session.get(f'/users/{user_id}')\n"
            "-    return resp.json()\n"
            "+    if user_id is None:\n"
            "+        raise ValueError('user_id must not be None')\n"
            "+    try:\n"
            "+        resp = session.get(f'/users/{user_id}', timeout=10)\n"
            "+        resp.raise_for_status()\n"
            "+        return resp.json()\n"
            "+    except TimeoutError:\n"
            "+        # Fix API timeout crash when upstream hangs\n"
            "+        return None\n"
        )
        res = self._classify(diff)
        self.assertEqual(res.primary_prefix, "unbreak")
        self.assertTrue(res.suggested_message.startswith("unbreak: "))

    def test_polish_ui_ux(self) -> None:
        diff = (
            "diff --git a/frontend/src/styles/dashboard.css b/frontend/src/styles/dashboard.css\n"
            "--- a/frontend/src/styles/dashboard.css\n"
            "+++ b/frontend/src/styles/dashboard.css\n"
            "@@ -1,5 +1,12 @@\n"
            " .dashboard-grid {\n"
            "-  gap: 8px;\n"
            "+  display: grid;\n"
            "+  grid-template-columns: repeat(3, 1fr);\n"
            "+  gap: 16px;\n"
            "+  padding: 24px;\n"
            "+  border-radius: 12px;\n"
            "+  transition: box-shadow 150ms ease;\n"
            " }\n"
        )
        res = self._classify(diff)
        self.assertEqual(res.primary_prefix, "polish")
        self.assertTrue(res.suggested_message.startswith("polish: "))

    def test_brainwave_ai_ml(self) -> None:
        diff = (
            "diff --git a/ml/pipeline/predictor.py b/ml/pipeline/predictor.py\n"
            "new file mode 100644\n"
            "--- /dev/null\n"
            "+++ b/ml/pipeline/predictor.py\n"
            "@@ -0,0 +1,16 @@\n"
            "+import torch\n"
            "+from transformers import AutoTokenizer, AutoModelForSequenceClassification\n"
            "+\n"
            "+def predict_sentiment(texts: list[str]) -> list[float]:\n"
            "+    tokenizer = AutoTokenizer.from_pretrained('distilbert-base-uncased')\n"
            "+    model = AutoModelForSequenceClassification.from_pretrained('distilbert-base-uncased')\n"
            "+    inputs = tokenizer(texts, return_tensors='pt', padding=True)\n"
            "+    with torch.no_grad():\n"
            "+        logits = model(**inputs).logits\n"
            "+    return torch.softmax(logits, dim=-1)[:, 1].tolist()\n"
        )
        res = self._classify(diff)
        self.assertEqual(res.primary_prefix, "brainwave")
        self.assertTrue(res.suggested_message.startswith("brainwave: "))

    def test_experiment_prototype(self) -> None:
        diff = (
            "diff --git a/experiments/spike_vector_cache.py b/experiments/spike_vector_cache.py\n"
            "new file mode 100644\n"
            "--- /dev/null\n"
            "+++ b/experiments/spike_vector_cache.py\n"
            "@@ -0,0 +1,10 @@\n"
            "+# Experimental prototype to test in-memory vector cache\n"
            "+def prototype_cache_lookup(query_vec, store):\n"
            "+    # POC: naive dot-product scan\n"
            "+    return max(store, key=lambda item: sum(a * b for a, b in zip(query_vec, item)))\n"
        )
        res = self._classify(diff)
        self.assertEqual(res.primary_prefix, "experiment")
        self.assertTrue(res.suggested_message.startswith("experiment: "))

    def test_blueprint_architecture_refactor(self) -> None:
        diff = (
            "diff --git a/src/middleware/auth.py b/src/core/auth_middleware.py\n"
            "similarity index 82%\n"
            "rename from src/middleware/auth.py\n"
            "rename to src/core/auth_middleware.py\n"
            "--- a/src/middleware/auth.py\n"
            "+++ b/src/core/auth_middleware.py\n"
            "@@ -1,6 +1,12 @@\n"
            "+from abc import ABC, abstractmethod\n"
            "+\n"
            "+class BaseAuthMiddleware(ABC):\n"
            "+    @abstractmethod\n"
            "+    def authenticate(self, request):\n"
            "+        raise NotImplementedError\n"
            "+\n"
            "-def check_auth(request):\n"
            "+class TokenAuthMiddleware(BaseAuthMiddleware):\n"
            "+    def authenticate(self, request):\n"
            "         return request.headers.get('Authorization')\n"
        )
        res = self._classify(diff)
        self.assertEqual(res.primary_prefix, "blueprint")
        self.assertTrue(res.suggested_message.startswith("blueprint: "))

    def test_scribble_documentation(self) -> None:
        diff = (
            "diff --git a/docs/INSTALLATION.md b/docs/INSTALLATION.md\n"
            "--- a/docs/INSTALLATION.md\n"
            "+++ b/docs/INSTALLATION.md\n"
            "@@ -1,3 +1,10 @@\n"
            " # Installation Guide\n"
            " \n"
            "+## Quick Start\n"
            "+\n"
            "+Run `pip install -e .` and then `whackiest install` to configure hooks.\n"
        )
        res = self._classify(diff)
        self.assertEqual(res.primary_prefix, "scribble")
        self.assertTrue(res.suggested_message.startswith("scribble: "))

    def test_tune_performance(self) -> None:
        diff = (
            "diff --git a/src/db/queries.py b/src/db/queries.py\n"
            "--- a/src/db/queries.py\n"
            "+++ b/src/db/queries.py\n"
            "@@ -1,8 +1,15 @@\n"
            "+from functools import lru_cache\n"
            "+\n"
            "+@lru_cache(maxsize=1024)\n"
            " def get_user_permissions(user_id: int):\n"
            "-    return [db.query_one(r) for r in db.get_role_ids(user_id)]\n"
            "+    # Batch query with caching to eliminate N+1 latency bottleneck\n"
            "+    role_ids = db.get_role_ids(user_id)\n"
            "+    return db.query_batch(role_ids)\n"
        )
        res = self._classify(diff)
        self.assertEqual(res.primary_prefix, "tune")
        self.assertTrue(res.suggested_message.startswith("tune: "))

    def test_checkpoint_tests(self) -> None:
        diff = (
            "diff --git a/tests/test_checkout.py b/tests/test_checkout.py\n"
            "new file mode 100644\n"
            "--- /dev/null\n"
            "+++ b/tests/test_checkout.py\n"
            "@@ -0,0 +1,14 @@\n"
            "+import unittest\n"
            "+\n"
            "+class TestCheckoutFlow(unittest.TestCase):\n"
            "+    def test_apply_coupon_discount(self):\n"
            "+        total = 100 - 20\n"
            "+        self.assertEqual(total, 80)\n"
        )
        res = self._classify(diff)
        self.assertEqual(res.primary_prefix, "checkpoint")
        self.assertTrue(res.suggested_message.startswith("checkpoint: "))

    def test_multi_category_diff_detection_and_split_recommendation(self) -> None:
        diff = (
            "diff --git a/docs/README.md b/docs/README.md\n"
            "--- a/docs/README.md\n"
            "+++ b/docs/README.md\n"
            "@@ -1,2 +1,12 @@\n"
            " # App\n"
            "+## Usage Guide\n"
            "+Detailed documentation for configuring webhooks and API keys.\n"
            "+Run the CLI with `--help` for all options.\n"
            "diff --git a/tests/test_webhooks.py b/tests/test_webhooks.py\n"
            "new file mode 100644\n"
            "--- /dev/null\n"
            "+++ b/tests/test_webhooks.py\n"
            "@@ -0,0 +1,15 @@\n"
            "+import unittest\n"
            "+class TestWebhooks(unittest.TestCase):\n"
            "+    def test_signature_verification(self):\n"
            "+        self.assertTrue(True)\n"
            "+    def test_retry_backoff(self):\n"
            "+        self.assertEqual(2 + 2, 4)\n"
        )
        res = self._classify(diff)
        self.assertTrue(res.is_multi_category or res.is_ambiguous)
        self.assertTrue(len(res.secondary_prefixes) >= 1)
        self.assertTrue(len(res.alternatives) >= 1)
        self.assertIsNotNone(res.split_recommendation)
        # Both scribble and checkpoint should be represented among primary + secondary
        detected = {res.primary_prefix, *res.secondary_prefixes}
        self.assertIn("scribble", detected)
        self.assertIn("checkpoint", detected)

    def test_concrete_message_includes_symbol_or_file_context(self) -> None:
        diff = (
            "diff --git a/src/payments/invoice_exporter.py b/src/payments/invoice_exporter.py\n"
            "new file mode 100644\n"
            "--- /dev/null\n"
            "+++ b/src/payments/invoice_exporter.py\n"
            "@@ -0,0 +1,10 @@\n"
            "+def export_invoice_pdf(invoice_id: str) -> bytes:\n"
            "+    return f'PDF:{invoice_id}'.encode('utf-8')\n"
        )
        res = self._classify(diff)
        msg = res.suggested_message
        valid, reason = validate_commit_message(msg)
        self.assertTrue(valid, f"Generated message should be valid: {msg} ({reason})")
        lower = msg.lower()
        self.assertTrue(
            "invoice" in lower or "export" in lower,
            f"Expected concrete symbol/file context in message, got: {msg}",
        )

    def test_validate_commit_message(self) -> None:
        # All 9 valid prefixes
        for prefix in VALID_PREFIXES:
            ok, _ = validate_commit_message(f"{prefix}: implement concrete change")
            self.assertTrue(ok, f"Expected prefix '{prefix}' to be valid")

        # Invalid messages
        for bad in (
            "",
            "   ",
            "feat: conventional commit prefix is not whackiest",
            "fix: bug",
            "random message without prefix",
            "whack:",
            "whack:   ",
            "WHACK: uppercase prefix",
        ):
            ok, reason = validate_commit_message(bad)
            self.assertFalse(ok, f"Expected '{bad}' to be invalid, got valid ({reason})")

        # Git special messages should be allowed
        for special in (
            "Merge branch 'main' into feature/hooks",
            "Merge pull request #42 from user/branch",
            'Revert "whack: add google login"',
        ):
            ok, reason = validate_commit_message(special)
            self.assertTrue(ok, f"Expected special git message '{special}' to be valid ({reason})")


if __name__ == "__main__":
    unittest.main()
