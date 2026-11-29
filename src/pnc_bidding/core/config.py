"""Application settings loaded from environment variables and `.env`."""

from __future__ import annotations

from functools import lru_cache
from typing import Literal

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Typed runtime configuration; secrets stay wrapped in SecretStr."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    # Application
    app_name: str = "PNC Bidding AI — Road Construction Tenders API"
    app_version: str = "0.1.0"
    app_env: Literal["development", "staging", "production", "test"] = "development"
    log_level: str = "INFO"

    # API Server
    api_host: str = "127.0.0.1"
    api_port: int = 8000
    cors_origins: str = "http://localhost:3000,http://127.0.0.1:3000,http://localhost:5173"
    admin_api_key: SecretStr | None = None

    # MongoDB
    mongodb_uri: SecretStr = Field(..., description="MongoDB connection URI")
    mongodb_db: str = "pnc"
    mongodb_server_selection_timeout_ms: int = 15_000

    # Scraper politeness & HTTP
    scraper_request_delay_seconds: float = Field(default=1.5, ge=0.2, le=30.0)
    scraper_timeout_seconds: float = Field(default=25.0, ge=5.0, le=120.0)
    scraper_max_pages_per_source: int = Field(default=20, ge=1, le=200)
    scraper_fetch_details: bool = True
    scraper_impersonate: str = "chrome_146"
    scraper_user_agent: str = (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/146.0.0.0 Safari/537.36"
    )
    scraper_ca_cert_file: str | None = None

    @property
    def cors_origin_list(self) -> list[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return cached settings instance."""
    return Settings()
