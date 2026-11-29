"""FastAPI application factory, lifespan wiring, middleware, and exception handlers."""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from pymongo.errors import ConnectionFailure

from bid_setu.api.schemas.common import ErrorBody, ErrorResponse
from bid_setu.api.v1.router import v1_router
from bid_setu.bootstrap import Services, build_services
from bid_setu.core.config import Settings, get_settings
from bid_setu.core.exceptions import AppError
from bid_setu.core.logging import configure_logging
from bid_setu.db.client import DatabaseManager
from bid_setu.db.indexes import ensure_indexes, ensure_search_indexes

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
        services: Services | None = None

        if connect_db:
            db = await db_manager.connect()
            try:
                await ensure_indexes(db)
                logger.info("Vector search index: %s", await ensure_search_indexes(db))
            except Exception as exc:
                logger.warning("Index verification deferred (DB unreachable at startup): %s", exc)

            services = build_services(cfg, db)
            app.state.services = services
            app.state.tender_repo = services.tenders
            app.state.ingest_runs_repo = services.ingest_runs
            app.state.tender_service = services.tender_service
            app.state.scrape_service = services.scrape_service
            app.state.brief_service = services.brief_service
            app.state.ingest_service = services.ingest_service
            app.state.insights_service = services.insights_service
            app.state.ask_service = services.ask_service

        try:
            yield
        finally:
            if services is not None:
                await services.ingest_service.shutdown()
                await services.llm.aclose()
            await db_manager.close()

    app = FastAPI(
        title=cfg.app_name,
        version=cfg.app_version,
        description=(
            "bid-setu: Indian government road-construction tenders with a verified brief, a "
            "corrigendum timeline, a deadline calendar and questions answered from the tender "
            "documents (NHIDCL active now; PMGSY / NHAI / MoRTH adapters ready)."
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

    @app.exception_handler(ConnectionFailure)
    async def handle_database_down(_request: Request, exc: ConnectionFailure) -> JSONResponse:
        logger.warning("Database connection failed: %s", type(exc).__name__)
        body = ErrorResponse(
            error=ErrorBody(
                code="database_unavailable",
                message="The database cannot be reached right now. Try again shortly.",
            )
        )
        return JSONResponse(status_code=503, content=body.model_dump())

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
