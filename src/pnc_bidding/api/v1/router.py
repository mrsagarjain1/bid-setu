"""API v1 router aggregation."""

from __future__ import annotations

from fastapi import APIRouter

from pnc_bidding.api.v1 import admin, health, metadata, tenders

v1_router = APIRouter(prefix="/api/v1")
v1_router.include_router(health.router)
v1_router.include_router(tenders.router)
v1_router.include_router(metadata.router)
v1_router.include_router(admin.router)
