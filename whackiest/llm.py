from __future__ import annotations

import json
import re
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

from whackiest.config import DEFAULT_MODELS, WhackiestConfig, load_config

_CODE_FENCE_RE = re.compile(
    r"^\s*```(?:json|JSON)?\s*\r?\n(.*?)\r?\n```\s*$",
    re.DOTALL,
)


class LLMClient:
    """Zero-dependency stdlib REST client for OpenAI, Gemini, and Anthropic."""

    def __init__(
        self,
        provider: str,
        api_key: str,
        model: str | None = None,
        base_url: str | None = None,
        timeout: int = 25,
    ) -> None:
        self.provider = provider.strip().lower()
        self.api_key = api_key
        self.model = model or DEFAULT_MODELS.get(self.provider, DEFAULT_MODELS["openai"])
        self.base_url = base_url.rstrip("/") if base_url else None
        self.timeout = timeout

    def complete(
        self,
        system_prompt: str,
        user_prompt: str,
        max_tokens: int = 800,
        temperature: float = 0.2,
    ) -> str | None:
        """Send a completion request and return the text response, or None on any failure."""
        try:
            if self.provider in {"openai", "openai-compatible", "openrouter", "groq"}:
                return self._complete_openai(system_prompt, user_prompt, max_tokens, temperature)
            if self.provider in {"gemini", "google"}:
                return self._complete_gemini(system_prompt, user_prompt, max_tokens, temperature)
            if self.provider in {"anthropic", "claude"}:
                return self._complete_anthropic(system_prompt, user_prompt, max_tokens, temperature)
            # Default to OpenAI-compatible chat completions if a custom base_url is provided.
            if self.base_url:
                return self._complete_openai(system_prompt, user_prompt, max_tokens, temperature)
            return None
        except Exception:
            return None

    def complete_json(
        self,
        system_prompt: str,
        user_prompt: str,
        max_tokens: int = 800,
        temperature: float = 0.2,
    ) -> dict[str, Any] | None:
        """Request a JSON object from the LLM and parse it safely, returning None on failure."""
        text = self.complete(
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            max_tokens=max_tokens,
            temperature=temperature,
        )
        if not text:
            return None
        return _parse_json_object(text)

    def _post_json(
        self,
        url: str,
        payload: dict[str, Any],
        headers: dict[str, str],
    ) -> dict[str, Any] | None:
        body = json.dumps(payload).encode("utf-8")
        req_headers = {
            "Content-Type": "application/json",
            "Accept": "application/json",
            **headers,
        }
        request = urllib.request.Request(url, data=body, headers=req_headers, method="POST")
        with urllib.request.urlopen(request, timeout=self.timeout) as response:
            raw = response.read().decode("utf-8", errors="replace")
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, dict) else None

    def _complete_openai(
        self,
        system_prompt: str,
        user_prompt: str,
        max_tokens: int,
        temperature: float,
    ) -> str | None:
        base = self.base_url or "https://api.openai.com/v1"
        url = base if base.endswith("/chat/completions") else f"{base}/chat/completions"
        payload: dict[str, Any] = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            "max_tokens": max_tokens,
            "temperature": temperature,
        }
        headers = {"Authorization": f"Bearer {self.api_key}"}
        data = self._post_json(url, payload, headers)
        if not data:
            return None
        choices = data.get("choices")
        if not isinstance(choices, list) or not choices:
            return None
        message = choices[0].get("message") if isinstance(choices[0], dict) else None
        if not isinstance(message, dict):
            return None
        content = message.get("content")
        return content.strip() if isinstance(content, str) and content.strip() else None

    def _complete_gemini(
        self,
        system_prompt: str,
        user_prompt: str,
        max_tokens: int,
        temperature: float,
    ) -> str | None:
        base = self.base_url or "https://generativelanguage.googleapis.com/v1beta"
        model_id = urllib.parse.quote(self.model, safe="")
        key_param = urllib.parse.quote(self.api_key, safe="")
        url = f"{base}/models/{model_id}:generateContent?key={key_param}"
        payload: dict[str, Any] = {
            "systemInstruction": {"parts": [{"text": system_prompt}]},
            "contents": [{"role": "user", "parts": [{"text": user_prompt}]}],
            "generationConfig": {
                "maxOutputTokens": max_tokens,
                "temperature": temperature,
            },
        }
        data = self._post_json(url, payload, headers={})
        if not data:
            return None
        candidates = data.get("candidates")
        if not isinstance(candidates, list) or not candidates:
            return None
        content = candidates[0].get("content") if isinstance(candidates[0], dict) else None
        parts = content.get("parts") if isinstance(content, dict) else None
        if not isinstance(parts, list):
            return None
        texts = [p.get("text", "") for p in parts if isinstance(p, dict) and isinstance(p.get("text"), str)]
        combined = "".join(texts).strip()
        return combined or None

    def _complete_anthropic(
        self,
        system_prompt: str,
        user_prompt: str,
        max_tokens: int,
        temperature: float,
    ) -> str | None:
        base = self.base_url or "https://api.anthropic.com/v1"
        url = base if base.endswith("/messages") else f"{base}/messages"
        payload: dict[str, Any] = {
            "model": self.model,
            "system": system_prompt,
            "messages": [{"role": "user", "content": user_prompt}],
            "max_tokens": max_tokens,
            "temperature": temperature,
        }
        headers = {
            "x-api-key": self.api_key,
            "anthropic-version": "2023-06-01",
        }
        data = self._post_json(url, payload, headers)
        if not data:
            return None
        content = data.get("content")
        if not isinstance(content, list):
            return None
        texts = [
            block.get("text", "")
            for block in content
            if isinstance(block, dict) and block.get("type") == "text" and isinstance(block.get("text"), str)
        ]
        combined = "".join(texts).strip()
        return combined or None


def _parse_json_object(raw_text: str) -> dict[str, Any] | None:
    """Strip optional markdown code fences and parse a JSON object safely."""
    cleaned = raw_text.strip()
    match = _CODE_FENCE_RE.match(cleaned)
    if match:
        cleaned = match.group(1).strip()

    try:
        parsed = json.loads(cleaned)
        if isinstance(parsed, dict):
            return parsed
    except (json.JSONDecodeError, ValueError):
        pass

    # Fallback: try extracting the outermost JSON object substring.
    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start != -1 and end != -1 and end > start:
        try:
            parsed = json.loads(cleaned[start : end + 1])
            if isinstance(parsed, dict):
                return parsed
        except (json.JSONDecodeError, ValueError):
            return None
    return None


def get_llm_client(config: WhackiestConfig | None = None) -> LLMClient | None:
    """Return a configured LLMClient, or None if disabled or no API key is available."""
    cfg = config if config is not None else load_config()
    if cfg.no_llm or not cfg.llm_api_key or not cfg.llm_provider:
        return None
    return LLMClient(
        provider=cfg.llm_provider,
        api_key=cfg.llm_api_key,
        model=cfg.llm_model,
        base_url=cfg.llm_base_url,
        timeout=cfg.timeout_seconds,
    )
