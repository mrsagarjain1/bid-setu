"""Protected administrative endpoints for scrape triggers, run logs, and expiry maintenance."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query

from pnc_bidding.api.deps import get_scrape_service, require_admin_api_key
from pnc_bidding.api.schemas.tenders import (
    ExpireStaleResponse,
    ScrapeRunResponse,
    ScrapeTriggerRequest,
)
from pnc_bidding.domain.models import SourceId
from pnc_bidding.services.scrape_service import ScrapeService

router = APIRouter(
    prefix="/admin",
    tags=["Admin"],
    dependencies=[Depends(require_admin_api_key)],
)


@router.post(
    "/scrape/all",
    response_model=list[ScrapeRunResponse],
    summary="Trigger all enabled portal scrapers concurrently",
)
async def trigger_scrape_all(
    body: ScrapeTriggerRequest | None = None,
    service: ScrapeService = Depends(get_scrape_service),
) -> list[ScrapeRunResponse]:
    req = body or ScrapeTriggerRequest()
    runs = await service.trigger_all_enabled(
        max_pages=req.max_pages,
        fetch_details=req.fetch_details,
    )
    return [ScrapeRunResponse.from_domain(r) for r in runs]


@router.post(
    "/scrape/{source}",
    response_model=ScrapeRunResponse,
    summary="Trigger a scrape for one specific portal source",
)
async def trigger_scrape_source(
    source: SourceId,
    body: ScrapeTriggerRequest | None = None,
    service: ScrapeService = Depends(get_scrape_service),
) -> ScrapeRunResponse:
    req = body or ScrapeTriggerRequest()
    run = await service.trigger_source(
        source,
        max_pages=req.max_pages,
        fetch_details=req.fetch_details,
    )
    return ScrapeRunResponse.from_domain(run)


@router.get(
    "/runs",
    response_model=list[ScrapeRunResponse],
    summary="List recent scrape audit runs",
)
async def list_scrape_runs(
    source: SourceId | None = Query(default=None),
    limit: int = Query(default=20, ge=1, le=100),
    service: ScrapeService = Depends(get_scrape_service),
) -> list[ScrapeRunResponse]:
    runs = await service.list_runs(source=source, limit=limit)
    return [ScrapeRunResponse.from_domain(r) for r in runs]


@router.post(
    "/expire-stale",
    response_model=ExpireStaleResponse,
    summary="Mark all past-due active tenders as expired in MongoDB",
)
async def expire_stale_tenders(
    service: ScrapeService = Depends(get_scrape_service),
) -> ExpireStaleResponse:
    count = await service.expire_stale_tenders()
    return ExpireStaleResponse(marked_expired=count)
