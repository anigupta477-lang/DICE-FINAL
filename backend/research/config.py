"""Configuration for the DICE Research Engine."""

from __future__ import annotations

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class ResearchConfig(BaseSettings):
    """Settings loaded from environment variables or .env without exposing secrets."""

    model_config = SettingsConfigDict(
        env_file=".env",
        extra="ignore",
        populate_by_name=True,
    )

    tavily_api_key: SecretStr | None = Field(default=None, alias="TAVILY_API_KEY")
    tavily_base_url: str = "https://api.tavily.com/search"
    tavily_timeout_s: float = 15.0
    tavily_max_results: int = 10

    page_timeout_s: float = Field(default=20.0, alias="DICE_RESEARCH_PAGE_TIMEOUT_S")
    headless: bool = Field(default=False, alias="DICE_RESEARCH_HEADLESS")
    inter_source_delay_ms: int = Field(
        default=250, alias="DICE_RESEARCH_INTER_SOURCE_DELAY_MS"
    )
    min_extracted_chars: int = Field(default=120, alias="DICE_RESEARCH_MIN_CHARS")
    max_extracted_chars: int = Field(default=16000, alias="DICE_RESEARCH_MAX_CHARS")
    passages_per_source: int = Field(
        default=5, alias="DICE_RESEARCH_PASSAGES_PER_SOURCE"
    )
    respect_robots: bool = Field(default=True, alias="DICE_RESEARCH_RESPECT_ROBOTS")
    allow_private_urls: bool = False

    @field_validator("tavily_api_key", mode="before")
    @classmethod
    def _empty_key_to_none(cls, value: object) -> object:
        if isinstance(value, str) and not value.strip():
            return None
        if isinstance(value, SecretStr) and not value.get_secret_value().strip():
            return None
        return value
