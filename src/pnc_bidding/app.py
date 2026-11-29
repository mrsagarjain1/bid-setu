"""FastAPI application factory, lifespan wiring, middleware, and exception handlers."""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from pnc_bidding.api.schemas.common import ErrorBody, ErrorResponse
from pnc_bidding.api.v1.router import v1_router
from pnc_bidding.core.config import Settings, get_settings
from pnc_bidding.core.exceptions import AppError
from pnc_bidding.core.logging import configure_logging
from pnc_bidding.db.client import DatabaseManager
from pnc_bidding.db.indexes import ensure_indexes
from pnc_bidding.db.repositories import RawPageRepository, ScrapeRunRepository, TenderRepository
from pnc_bidding.scraper.registry import ScraperRegistry
from pnc_bidding.scraper.runner import ScrapeOrchestrator
from pnc_bidding.services.scrape_service import ScrapeService
from pnc_bidding.services.tender_service import TenderService

logger = logging.getLogger(__name__)


def create_app(
    settings: Settings | None = None,
    *,
    connect_db: bool = True,
) -> FastAPI:
    """Create and configure the FastAPI application instance."""
    cfg = settings or get_settings()
    configure_logging(cfg.log_level)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        app.state.settings = cfg
        db_manager = DatabaseManager(cfg)
        app.state.db_manager = db_manager

        if connect_db:
            db = await db_manager.connect()
            try:
                await ensure_indexes(db)
            except Exception as exc:
                logger.warning("Index verification deferred (DB unreachable at startup): %s", exc)

            tenders_repo = TenderRepository(db)
            raw_pages_repo = RawPageRepository(db)
            runs_repo = ScrapeRunRepository(db)
            registry = ScraperRegistry()
            orchestrator = ScrapeOrchestrator(
                settings=cfg,
                registry=registry,
                tenders_repo=tenders_repo,
                raw_pages_repo=raw_pages_repo,
                runs_repo=runs_repo,
            )
            app.state.tender_service = TenderService(
                tenders_repo=tenders_repo,
                runs_repo=runs_repo,
                registry=registry,
            )
            app.state.scrape_service = ScrapeService(
                orchestrator=orchestrator,
                runs_repo=runs_repo,
                tenders_repo=tenders_repo,
            )

        try:
            yield
        finally:
            await db_manager.close()

    app = FastAPI(
        title=cfg.app_name,
        version=cfg.app_version,
        description=(
            "Backend API for Indian government road-construction tenders "
            "(NHIDCL active now; PMGSY / NHAI / MoRTH adapters ready). "
            "Designed for Tender247-style UI integration and downstream LangChain AI."
        ),
        lifespan=lifespan,
        docs_url="/docs",
        redoc_url="/redoc",
    )

    app.add_middleware(
        CORSMiddleware,
        allow_origins=cfg.cors_origin_list,
        allow_credentials=True,
        allow_methods=["GET", "POST", "OPTIONS"],
        allow_headers=["Authorization", "Content-Type", "X-API-Key"],
    )

    @app.exception_handler(AppError)
    async def handle_app_error(_request: Request, exc: AppError) -> JSONResponse:
        body = ErrorResponse(
            error=ErrorBody(code=exc.code, message=exc.message, details=exc.details)
        )
        return JSONResponse(status_code=exc.http_status, content=body.model_dump())

    @app.get("/", include_in_schema=False)
    async def root() -> dict[str, str]:
        return {
            "service": cfg.app_name,
            "version": cfg.app_version,
            "docs": "/docs",
            "health": "/api/v1/health",
        }

    app.include_router(v1_router)
    return app
