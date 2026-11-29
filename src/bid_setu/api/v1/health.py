"""Health check endpoint verifying API and MongoDB readiness."""

from __future__ import annotations

from fastapi import APIRouter, Depends, status
from fastapi.responses import JSONResponse

from bid_setu.api.deps import get_app_settings, get_db_manager
from bid_setu.api.schemas.common import HealthResponse
from bid_setu.core.config import Settings
from bid_setu.db.client import DatabaseManager

router = APIRouter(tags=["Health"])


@router.get("/health", response_model=HealthResponse, summary="Liveness & database check")
async def health_check(
    settings: Settings = Depends(get_app_settings),
    db_manager: DatabaseManager = Depends(get_db_manager),
) -> HealthResponse | JSONResponse:
    db_ok = await db_manager.ping()
    payload = HealthResponse(
        status="ok" if db_ok else "degraded",
        database="connected" if db_ok else "unreachable",
        version=settings.app_version,
        environment=settings.app_env,
    )
    if not db_ok:
        return JSONResponse(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            content=payload.model_dump(),
        )
    return payload
