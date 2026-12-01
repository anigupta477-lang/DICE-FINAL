"""Application configuration loaded from environment variables and .env."""

from __future__ import annotations

from functools import lru_cache
from typing import Literal

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Runtime settings for the DICE FastAPI backend."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    dice_host: str = "127.0.0.1"
    dice_port: int = 8000
    dice_max_sources: int = Field(default=6, ge=1, le=6)
    dice_log_level: str = "INFO"
    dice_logbook_path: str = "logs/workflow_logbook.jsonl"
    dice_sessions_dir: str = "data/sessions"
    dice_synthesis_enabled: bool = False
    dice_research_engine_mode: Literal["real", "mock"] = "real"
    dice_research_engine_module: str = "research:run_research"
    dice_llm_provider: Literal["ollama", "bedrock", "gemini"] = "ollama"
    dice_env: Literal["development", "production"] = "development"
    dice_storage_backend: Literal["file", "postgres", "supabase"] = "file"
    dice_browser_mode: Literal["local", "remote"] = "local"
    dice_auth_required: bool = False
    dice_allowed_origins: str = ""
    dice_remote_browser_timeout_seconds: float = Field(default=30.0, gt=0)

    database_url: str = ""
    supabase_url: str = ""
    supabase_jwt_secret: str = ""
    supabase_jwks_url: str = ""
    supabase_jwt_audience: str = "authenticated"

    ollama_base_url: str = "http://127.0.0.1:11434"
    ollama_model: str = ""
    ollama_synthesis_model: str = ""
    ollama_gatekeeper_model: str = ""
    ollama_timeout_seconds: float = Field(default=300.0, gt=0)
    ollama_health_timeout_seconds: float = Field(default=3.0, gt=0)
    ollama_temperature: float = Field(default=0.2, ge=0.0, le=2.0)
    ollama_think: bool = False
    ollama_max_retries: int = Field(default=1, ge=0, le=5)

    aws_region: str = "us-east-1"
    aws_profile: str = ""
    aws_access_key_id: str = ""
    aws_secret_access_key: str = ""
    aws_session_token: str = ""
    bedrock_model: str = "us.amazon.nova-micro-v1:0"
    bedrock_synthesis_model: str = ""
    bedrock_gatekeeper_model: str = ""
    bedrock_max_tokens: int = Field(default=2048, ge=256, le=8192)
    bedrock_temperature: float = Field(default=0.2, ge=0.0, le=1.0)
    bedrock_timeout_seconds: float = Field(default=60.0, gt=0)

    gemini_api_key: str = ""
    gemini_model: str = "gemini-flash-lite-latest"
    gemini_synthesis_model: str = ""
    gemini_gatekeeper_model: str = ""
    gemini_max_output_tokens: int = Field(default=2048, ge=256, le=8192)
    gemini_temperature: float = Field(default=0.2, ge=0.0, le=2.0)
    gemini_timeout_seconds: float = Field(default=60.0, gt=0)

    elevenlabs_api_key: str = ""
    elevenlabs_voice_id: str = ""
    elevenlabs_stt_model: str = "scribe_v3"
    elevenlabs_tts_model: str = "eleven_flash_v2_5"
    elevenlabs_base_url: str = "https://api.elevenlabs.io"
    elevenlabs_timeout_seconds: float = Field(default=30.0, gt=0)

    @field_validator("dice_max_sources", mode="before")
    @classmethod
    def _clamp_max_sources(cls, value: int | str) -> int:
        parsed = int(value)
        return max(1, min(6, parsed))

    @field_validator("ollama_base_url", "elevenlabs_base_url", "supabase_url")
    @classmethod
    def _strip_trailing_slash(cls, value: str) -> str:
        return value.rstrip("/")

    @property
    def effective_synthesis_model(self) -> str:
        """Model used by the Synthesis Agent."""
        if self.dice_llm_provider == "bedrock":
            return self.bedrock_synthesis_model.strip() or self.bedrock_model.strip()
        if self.dice_llm_provider == "gemini":
            return self.gemini_synthesis_model.strip() or self.gemini_model.strip()
        return self.ollama_synthesis_model.strip() or self.ollama_model.strip()

    @property
    def effective_gatekeeper_model(self) -> str:
        """Model used by the Gatekeeper Agent."""
        if self.dice_llm_provider == "bedrock":
            return self.bedrock_gatekeeper_model.strip() or self.bedrock_model.strip()
        if self.dice_llm_provider == "gemini":
            return self.gemini_gatekeeper_model.strip() or self.gemini_model.strip()
        return self.ollama_gatekeeper_model.strip() or self.ollama_model.strip()


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return cached settings instance."""
    return Settings()
