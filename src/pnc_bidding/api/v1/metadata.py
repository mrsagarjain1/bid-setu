"""UI metadata endpoints: filter facets, subcategory chips, KPI stats, and source health."""

from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Depends, Query

from pnc_bidding.api.deps import get_tender_service
from pnc_bidding.api.schemas.tenders import (
    CategoryCountResponse,
    FiltersResponse,
    SourceStatusResponse,
    StatsResponse,
)
from pnc_bidding.services.tender_service import TenderService

router = APIRouter(tags=["Metadata"])


@router.get(
    "/filters",
    response_model=FiltersResponse,
    summary="Dynamic filter options (states, cities, sources, subcategories, bounds)",
)
async def get_filters(
    status: Literal["active", "expired", "all"] = Query(default="active"),
    road_only: bool = Query(default=True),
    service: TenderService = Depends(get_tender_service),
) -> FiltersResponse:
    data = await service.get_filters(road_only=road_only, status=status)
    return FiltersResponse.model_validate(data)


@router.get(
    "/categories",
    response_model=list[CategoryCountResponse],
    summary="Road construction subcategory chips with live counts",
)
async def get_categories(
    status: Literal["active", "expired", "all"] = Query(default="active"),
    service: TenderService = Depends(get_tender_service),
) -> list[CategoryCountResponse]:
    rows = await service.get_categories(status=status)
    return [CategoryCountResponse.model_validate(r) for r in rows]


@router.get(
    "/stats",
    response_model=StatsResponse,
    summary="Dashboard summary counts (active, closing today/7d, updated today)",
)
async def get_stats(
    road_only: bool = Query(default=True),
    service: TenderService = Depends(get_tender_service),
) -> StatsResponse:
    data = await service.get_stats(road_only=road_only)
    return StatsResponse.model_validate(data)


@router.get(
    "/sources",
    response_model=list[SourceStatusResponse],
    summary="Configured government tender portals and their last scrape status",
)
async def get_sources(
    service: TenderService = Depends(get_tender_service),
) -> list[SourceStatusResponse]:
    pairs = await service.list_sources()
    return [SourceStatusResponse.from_parts(desc, run) for desc, run in pairs]
