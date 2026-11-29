"""Tender listing, filtering, pagination, and detail endpoints."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Literal

from fastapi import APIRouter, Depends, Query

from pnc_bidding.api.deps import get_tender_service
from pnc_bidding.api.schemas.common import PaginatedResponse, PaginationMeta
from pnc_bidding.api.schemas.tenders import TenderCardResponse, TenderDetailResponse
from pnc_bidding.db.repositories.tenders import SortOrder, TenderQuery
from pnc_bidding.domain.models import SourceId
from pnc_bidding.services.tender_service import TenderService

router = APIRouter(prefix="/tenders", tags=["Tenders"])


@router.get(
    "",
    response_model=PaginatedResponse[TenderCardResponse],
    summary="Search and filter road-construction tenders (paginated)",
)
async def list_tenders(
    status: Literal["active", "expired", "all"] = Query(
        default="active",
        description="Filter by live status (`active` enforces closing_at > now).",
    ),
    road_only: bool = Query(
        default=True,
        description="When true (default), return only road/highway/bridge/tunnel tenders.",
    ),
    q: str | None = Query(
        default=None,
        max_length=200,
        description="Keyword search across title, tender ID, organization, state, and tags.",
    ),
    state: str | None = Query(default=None, description="Exact state name filter."),
    city: str | None = Query(default=None, description="Exact city name filter."),
    source: SourceId | None = Query(default=None, description="Government portal source filter."),
    subcategory: str | None = Query(
        default=None,
        description="Road subcategory chip slug (e.g., `highway-construction`, `bridges-tunnels`).",
    ),
    organization: str | None = Query(default=None, description="Organization substring filter."),
    has_corrigendum: bool | None = Query(
        default=None, description="Filter tenders with corrigenda."
    ),
    value_min: float | None = Query(
        default=None, ge=0, description="Minimum estimated value (INR)."
    ),
    value_max: float | None = Query(
        default=None, ge=0, description="Maximum estimated value (INR)."
    ),
    closing_from: datetime | None = Query(
        default=None, description="Minimum bid due date (ISO 8601)."
    ),
    closing_to: datetime | None = Query(
        default=None, description="Maximum bid due date (ISO 8601)."
    ),
    sort: SortOrder = Query(
        default="latest_updated",
        description="Sort order: `latest_updated`, `closing_soon`, `closing_latest`, `value_desc`, `value_asc`.",
    ),
    page: int = Query(default=1, ge=1, description="1-based page number."),
    page_size: int = Query(default=50, ge=1, le=100, description="Results per page (max 100)."),
    service: TenderService = Depends(get_tender_service),
) -> PaginatedResponse[TenderCardResponse]:
    now = datetime.now(UTC)
    query = TenderQuery(
        status=status,
        road_only=road_only,
        q=q,
        state=state,
        city=city,
        source=source,
        subcategory=subcategory,
        organization=organization,
        has_corrigendum=has_corrigendum,
        value_min=value_min,
        value_max=value_max,
        closing_from=closing_from,
        closing_to=closing_to,
        sort=sort,
        page=page,
        page_size=page_size,
    )
    tenders, total, total_pages = await service.list_tenders(query, now=now)
    return PaginatedResponse(
        items=[TenderCardResponse.from_domain(t, now=now) for t in tenders],
        pagination=PaginationMeta(
            page=page,
            page_size=page_size,
            total=total,
            total_pages=total_pages,
            has_next=page < total_pages,
            has_prev=page > 1 and total_pages > 0,
        ),
    )


@router.get(
    "/{tender_id}",
    response_model=TenderDetailResponse,
    summary="Get full details, documents, and change history for one tender",
)
async def get_tender_detail(
    tender_id: str,
    service: TenderService = Depends(get_tender_service),
) -> TenderDetailResponse:
    now = datetime.now(UTC)
    tender = await service.get_tender(tender_id)
    return TenderDetailResponse.from_domain(tender, now=now)
