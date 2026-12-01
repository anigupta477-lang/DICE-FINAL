"""AWS Bedrock Converse API provider client with adaptive retries and strict JSON output."""

from __future__ import annotations

import asyncio
import json
import logging
from typing import Any

import boto3
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError, NoCredentialsError, PartialCredentialsError

from app.config import Settings
from app.providers.ollama import (
    OllamaConfigError,
    OllamaError,
    OllamaHealthStatus,
    OllamaModelNotFoundError,
    OllamaResponseError,
    OllamaTimeoutError,
    OllamaUnavailableError,
    _strip_json_fences,
)

logger = logging.getLogger(__name__)


class BedrockClient:
    """Async wrapper around boto3 bedrock-runtime Converse API."""

    def __init__(
        self,
        settings: Settings,
        runtime_client: Any | None = None,
        sts_client: Any | None = None,
    ) -> None:
        self.settings = settings
        self._runtime_client = runtime_client
        self._sts_client = sts_client

    def _build_session(self) -> boto3.Session:
        session_kwargs: dict[str, Any] = {"region_name": self.settings.aws_region}
        if self.settings.aws_profile.strip():
            session_kwargs["profile_name"] = self.settings.aws_profile.strip()
        if self.settings.aws_access_key_id.strip() and self.settings.aws_secret_access_key.strip():
            session_kwargs["aws_access_key_id"] = self.settings.aws_access_key_id.strip()
            session_kwargs["aws_secret_access_key"] = self.settings.aws_secret_access_key.strip()
            if self.settings.aws_session_token.strip():
                session_kwargs["aws_session_token"] = self.settings.aws_session_token.strip()
        return boto3.Session(**session_kwargs)

    def _get_runtime_client(self) -> Any:
        if self._runtime_client is None:
            session = self._build_session()
            cfg = Config(
                retries={"max_attempts": 5, "mode": "adaptive"},
                read_timeout=int(self.settings.bedrock_timeout_seconds),
                connect_timeout=5,
            )
            self._runtime_client = session.client("bedrock-runtime", config=cfg)
        return self._runtime_client

    def _get_sts_client(self) -> Any:
        if self._sts_client is None:
            session = self._build_session()
            cfg = Config(retries={"max_attempts": 2, "mode": "standard"}, connect_timeout=3, read_timeout=3)
            self._sts_client = session.client("sts", config=cfg)
        return self._sts_client

    async def close(self) -> None:
        """No-op close hook matching OllamaClient interface."""
        return None

    async def check_health(self) -> OllamaHealthStatus:
        """Verify AWS credentials and configured Bedrock model."""
        model = self.settings.bedrock_model.strip()
        base_url = f"bedrock://{self.settings.aws_region}"
        if not model:
            return OllamaHealthStatus(
                reachable=False,
                base_url=base_url,
                model="",
                model_available=False,
                error="BEDROCK_MODEL is not configured",
            )

        try:
            sts = self._get_sts_client()
            await asyncio.to_thread(sts.get_caller_identity)
            return OllamaHealthStatus(
                reachable=True,
                base_url=base_url,
                model=model,
                model_available=True,
                error=None,
            )
        except (NoCredentialsError, PartialCredentialsError):
            return OllamaHealthStatus(
                reachable=False,
                base_url=base_url,
                model=model,
                model_available=False,
                error="AWS credentials not configured for Bedrock",
            )
        except ClientError as exc:
            code = exc.response.get("Error", {}).get("Code", "ClientError")
            return OllamaHealthStatus(
                reachable=False,
                base_url=base_url,
                model=model,
                model_available=False,
                error=f"AWS credential check failed ({code})",
            )
        except BotoCoreError as exc:
            return OllamaHealthStatus(
                reachable=False,
                base_url=base_url,
                model=model,
                model_available=False,
                error=f"AWS Bedrock unavailable: {exc}",
            )

    async def chat_json(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        model: str | None = None,
        cancel_event: asyncio.Event | None = None,
    ) -> dict[str, Any]:
        """Execute a JSON-formatted Converse call against AWS Bedrock."""
        target_model = (model or self.settings.bedrock_model).strip()
        if not target_model:
            raise OllamaConfigError("BEDROCK_MODEL is not configured")

        if cancel_event is not None and cancel_event.is_set():
            raise asyncio.CancelledError("Job cancelled before Bedrock request")

        client = self._get_runtime_client()

        def _invoke_converse() -> dict[str, Any]:
            return client.converse(
                modelId=target_model,
                system=[{"text": system_prompt}],
                messages=[{"role": "user", "content": [{"text": user_prompt}]}],
                inferenceConfig={
                    "maxTokens": self.settings.bedrock_max_tokens,
                    "temperature": self.settings.bedrock_temperature,
                },
            )

        try:
            response = await self._run_with_cancel(_invoke_converse, cancel_event)
        except asyncio.CancelledError:
            raise
        except (NoCredentialsError, PartialCredentialsError) as exc:
            raise OllamaUnavailableError(
                "AWS credentials are missing or incomplete for Bedrock."
            ) from exc
        except ClientError as exc:
            code = exc.response.get("Error", {}).get("Code", "ClientError")
            if code in ("ResourceNotFoundException",):
                raise OllamaModelNotFoundError(
                    f"Configured Bedrock model '{target_model}' was not found in {self.settings.aws_region}"
                ) from exc
            if code in ("ThrottlingException",):
                raise OllamaTimeoutError(
                    "Bedrock rate limit reached (ThrottlingException); please retry shortly."
                ) from exc
            if code in ("ModelTimeoutException",):
                raise OllamaTimeoutError(
                    f"Bedrock request timed out after {self.settings.bedrock_timeout_seconds}s"
                ) from exc
            if code in ("AccessDeniedException", "UnrecognizedClientException", "InvalidClientTokenId"):
                raise OllamaUnavailableError(
                    f"AWS Bedrock access denied or invalid credentials ({code})."
                ) from exc
            raise OllamaUnavailableError(f"AWS Bedrock error ({code}).") from exc
        except BotoCoreError as exc:
            raise OllamaUnavailableError(f"AWS Bedrock transport error: {exc}") from exc

        blocks = response.get("output", {}).get("message", {}).get("content", [])
        text_parts = [b.get("text", "") for b in blocks if isinstance(b, dict) and "text" in b]
        content = "\n".join(text_parts).strip()
        if not content:
            raise OllamaResponseError("Bedrock returned empty message content")

        try:
            parsed = json.loads(_strip_json_fences(content))
        except json.JSONDecodeError as exc:
            raise OllamaResponseError(f"Invalid JSON from Bedrock: {exc}") from exc

        if not isinstance(parsed, dict):
            raise OllamaResponseError("Bedrock JSON response must be an object")
        return parsed

    async def _run_with_cancel(
        self,
        fn: Any,
        cancel_event: asyncio.Event | None,
    ) -> dict[str, Any]:
        coro = asyncio.to_thread(fn)
        if cancel_event is None:
            return await coro

        call_task = asyncio.create_task(coro)
        cancel_task = asyncio.create_task(cancel_event.wait())
        try:
            done, pending = await asyncio.wait(
                {call_task, cancel_task},
                return_when=asyncio.FIRST_COMPLETED,
            )
            for task in pending:
                task.cancel()
            if cancel_task in done and cancel_event.is_set():
                raise asyncio.CancelledError("Job cancelled during Bedrock inference")
            return await call_task
        except BaseException:
            if not call_task.done():
                call_task.cancel()
            if not cancel_task.done():
                cancel_task.cancel()
            raise
