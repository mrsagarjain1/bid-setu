"""Protected administrative endpoints for scrape triggers, run logs, and expiry maintenance."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query, status

from bid_setu.api.deps import (
    get_ingest_runs_repo,
    get_ingest_service,
    get_scrape_service,
    get_tender_repo,
    require_admin_api_key,
)
from bid_setu.api.schemas.ai import IngestRunResponse, IngestTriggerRequest
from bid_setu.api.schemas.tenders import (
    ExpireStaleResponse,
    ScrapeRunResponse,
    ScrapeTriggerRequest,
)
from bid_setu.core.exceptions import NotFoundError
from bid_setu.db.repositories import IngestRunRepository, TenderRepository
from bid_setu.domain.models import SourceId
from bid_setu.ingest.service import IngestService, pick_tender_ids
from bid_setu.services.scrape_service import ScrapeService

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


@router.post(
    "/ingest",
    response_model=IngestRunResponse,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Read the documents of tenders in the background (download, OCR, chunk, brief)",
)
async def trigger_ingest(
    body: IngestTriggerRequest | None = None,
    service: IngestService = Depends(get_ingest_service),
    tenders: TenderRepository = Depends(get_tender_repo),
) -> IngestRunResponse:
    request = body or IngestTriggerRequest()
    tender_ids = await pick_tender_ids(tenders, tender_refs=request.tender_ids, limit=request.limit)
    run = await service.start(tender_ids, force=request.force, make_briefs=request.make_briefs)
    return IngestRunResponse.from_domain(run)


@router.get(
    "/ingest/runs",
    response_model=list[IngestRunResponse],
    summary="List recent document ingest runs",
)
async def list_ingest_runs(
    limit: int = Query(default=20, ge=1, le=100),
    runs: IngestRunRepository = Depends(get_ingest_runs_repo),
) -> list[IngestRunResponse]:
    return [IngestRunResponse.from_domain(r) for r in await runs.list_recent(limit=limit)]


@router.get(
    "/ingest/runs/{run_id}",
    response_model=IngestRunResponse,
    summary="Progress of one document ingest run",
)
async def get_ingest_run(
    run_id: str,
    runs: IngestRunRepository = Depends(get_ingest_runs_repo),
) -> IngestRunResponse:
    run = await runs.get(run_id)
    if run is None:
        raise NotFoundError(f"Ingest run not found: {run_id}")
    return IngestRunResponse.from_domain(run)
