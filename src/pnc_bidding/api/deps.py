"""FastAPI dependency providers and constant-time admin API key guard."""

from __future__ import annotations

import hmac

from fastapi import Depends, Header, Request

from pnc_bidding.core.config import Settings
from pnc_bidding.core.exceptions import UnauthorizedError
from pnc_bidding.db.client import DatabaseManager
from pnc_bidding.services.scrape_service import ScrapeService
from pnc_bidding.services.tender_service import TenderService


def get_app_settings(request: Request) -> Settings:
    return request.app.state.settings


def get_db_manager(request: Request) -> DatabaseManager:
    return request.app.state.db_manager


def get_tender_service(request: Request) -> TenderService:
    return request.app.state.tender_service


def get_scrape_service(request: Request) -> ScrapeService:
    return request.app.state.scrape_service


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
