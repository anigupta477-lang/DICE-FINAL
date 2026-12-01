"""Configuration for the DICE Research Engine."""

from __future__ import annotations

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import (
    BaseSettings,
    PydanticBaseSettingsSource,
    SettingsConfigDict,
)

# Security settings that only code can change, never the environment or a .env file.
_CODE_ONLY_FIELDS = frozenset(
    {"allow_private_urls", "max_redirects", "max_response_bytes", "max_page_bytes"}
)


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
    # Test-only: lets the engine reach loopback and private addresses.
    allow_private_urls: bool = False
    max_redirects: int = Field(default=5, ge=0, le=20)
    # Decoded size of one HTML document.
    max_response_bytes: int = Field(default=10 * 1024 * 1024, ge=1)
    # Bytes received from the network for one top-level navigation.
    max_page_bytes: int = Field(default=100 * 1024 * 1024, ge=1)

    @classmethod
    def settings_customise_sources(
        cls,
        settings_cls: type[BaseSettings],
        init_settings: PydanticBaseSettingsSource,
        env_settings: PydanticBaseSettingsSource,
        dotenv_settings: PydanticBaseSettingsSource,
        file_secret_settings: PydanticBaseSettingsSource,
    ) -> tuple[PydanticBaseSettingsSource, ...]:
        def without_code_only(source: PydanticBaseSettingsSource):
            def load() -> dict[str, object]:
                return {
                    key: value
                    for key, value in source().items()
                    if key.lower() not in _CODE_ONLY_FIELDS
                }

            return load

        return (
            init_settings,
            without_code_only(env_settings),
            without_code_only(dotenv_settings),
            without_code_only(file_secret_settings),
        )

    @field_validator("tavily_api_key", mode="before")
    @classmethod
    def _empty_key_to_none(cls, value: object) -> object:
        if isinstance(value, str) and not value.strip():
            return None
        if isinstance(value, SecretStr) and not value.get_secret_value().strip():
            return None
        return value
