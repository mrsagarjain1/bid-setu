"""Application settings loaded from environment variables and `.env`."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

ReasoningEffort = Literal["none", "low", "medium", "high", "xhigh", "max"]


class Settings(BaseSettings):
    """Typed runtime configuration; secrets stay wrapped in SecretStr."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    # Application
    app_name: str = "bid-setu — Road Construction Tenders API"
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

    # Amazon Bedrock: Kimi K3.1 through the OpenAI-compatible Chat Completions endpoint.
    # The bearer token uses the name AWS SDKs read on their own.
    aws_bearer_token_bedrock: SecretStr | None = None
    aws_region: str = "us-east-1"
    bedrock_model_id: str = "global.moonshotai.kimi-k3.1"
    llm_reasoning_effort: ReasoningEffort = "low"
    llm_extraction_reasoning_effort: ReasoningEffort = "medium"
    llm_timeout_seconds: float = Field(default=300.0, ge=10.0, le=900.0)
    llm_max_retries: int = Field(default=3, ge=0, le=8)
    llm_max_concurrency: int = Field(default=4, ge=1, le=16)

    # Document ingest: download, read, OCR and chunk the PDFs of each tender
    data_dir: Path = Path("data")
    ingest_document_timeout_seconds: float = Field(default=240.0, ge=10.0, le=1800.0)
    ingest_max_document_mb: int = Field(default=80, ge=1, le=500)
    ingest_download_concurrency: int = Field(default=2, ge=1, le=8)
    ingest_tender_concurrency: int = Field(default=2, ge=1, le=8)
    ocr_enabled: bool = True
    tesseract_cmd: str | None = None
    ocr_dpi: int = Field(default=300, ge=100, le=600)
    ocr_max_pages_per_document: int = Field(default=60, ge=0, le=1000)
    ocr_concurrency: int = Field(default=2, ge=1, le=8)
    ocr_timeout_seconds: float = Field(default=120.0, ge=5.0, le=900.0)

    # Chunking and retrieval (hybrid: Atlas auto-embedding vector search + MongoDB text search)
    chunk_max_words: int = Field(default=500, ge=100, le=1500)
    chunk_overlap_words: int = Field(default=100, ge=0, le=500)
    retrieval_top_k: int = Field(default=12, ge=1, le=30)
    retrieval_keyword_slots: int = Field(default=3, ge=0, le=10)
    retrieval_num_candidates: int = Field(default=150, ge=20, le=1000)
    retrieval_max_scope_tenders: int = Field(default=200, ge=1, le=2000)
    ask_max_question_chars: int = Field(default=1000, ge=50, le=4000)

    # Tender brief (summary)
    brief_max_input_tokens: int = Field(default=220_000, ge=10_000, le=900_000)
    brief_max_corrigendum_pages: int = Field(default=6, ge=1, le=50)

    @model_validator(mode="after")
    def _check_chunk_sizes(self) -> Settings:
        if self.chunk_overlap_words >= self.chunk_max_words:
            raise ValueError("chunk_overlap_words must be smaller than chunk_max_words")
        return self

    @property
    def cors_origin_list(self) -> list[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]

    @property
    def bedrock_base_url(self) -> str:
        """OpenAI-compatible Chat Completions endpoint of Bedrock for the configured Region."""
        return f"https://bedrock-runtime.{self.aws_region}.amazonaws.com/openai/v1"

    @property
    def llm_configured(self) -> bool:
        return bool(
            self.aws_bearer_token_bedrock and self.aws_bearer_token_bedrock.get_secret_value()
        )


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return cached settings instance."""
    return Settings()
