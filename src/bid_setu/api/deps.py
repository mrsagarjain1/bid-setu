"""FastAPI dependency providers and constant-time admin API key guard."""

from __future__ import annotations

import hmac

from fastapi import Depends, Header, Request

from bid_setu.brief.service import BriefService
from bid_setu.core.config import Settings
from bid_setu.core.exceptions import UnauthorizedError
from bid_setu.db.client import DatabaseManager
from bid_setu.db.repositories import IngestRunRepository, TenderRepository
from bid_setu.ingest.service import IngestService
from bid_setu.rag.ask import AskService
from bid_setu.services.insights_service import InsightsService
from bid_setu.services.scrape_service import ScrapeService
from bid_setu.services.tender_service import TenderService


def get_app_settings(request: Request) -> Settings:
    return request.app.state.settings


def get_db_manager(request: Request) -> DatabaseManager:
    return request.app.state.db_manager


def get_tender_service(request: Request) -> TenderService:
    return request.app.state.tender_service


def get_scrape_service(request: Request) -> ScrapeService:
    return request.app.state.scrape_service


def get_insights_service(request: Request) -> InsightsService:
    return request.app.state.insights_service


def get_brief_service(request: Request) -> BriefService:
    return request.app.state.brief_service


def get_ask_service(request: Request) -> AskService:
    return request.app.state.ask_service


def get_ingest_service(request: Request) -> IngestService:
    return request.app.state.ingest_service


def require_admin_api_key(
    x_api_key: str | None = Header(default=None, alias="X-API-Key"),
    settings: Settings = Depends(get_app_settings),
) -> None:
    """Fail-closed API key check for administrative endpoints."""
    configured = settings.admin_api_key.get_secret_value() if settings.admin_api_key else ""
    if not configured:
        raise UnauthorizedError("Admin API key is not configured on the server.")
    if not x_api_key or not hmac.compare_digest(x_api_key, configured):
        raise UnauthorizedError("Missing or invalid X-API-Key header.")


def get_tender_repo(request: Request) -> TenderRepository:
    return request.app.state.tender_repo


def get_ingest_runs_repo(request: Request) -> IngestRunRepository:
    return request.app.state.ingest_runs_repo
