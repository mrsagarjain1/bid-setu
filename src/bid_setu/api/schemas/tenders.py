"""Tender, filter, category, stats, source, and admin API schemas."""

from __future__ import annotations

import math
from datetime import UTC, datetime

from pydantic import BaseModel, Field

from bid_setu.domain.classifier import get_subcategory_label
from bid_setu.domain.models import (
    IST,
    DocumentKind,
    ScrapeRun,
    ScrapeRunStatus,
    SourceId,
    Tender,
    TenderStatus,
    compute_tender_status,
    format_inr_compact,
)
from bid_setu.scraper.base import SourceDescriptor


class SubcategoryTag(BaseModel):
    slug: str
    label: str


class TenderDocumentResponse(BaseModel):
    kind: DocumentKind
    label: str
    url: str


class TenderChangeEventResponse(BaseModel):
    recorded_at: datetime
    field: str
    old_value: str | None = None
    new_value: str | None = None


def describe_change(tender: Tender) -> tuple[bool, str | None]:
    """Whether the tender changed after it was published, and a short note about it."""
    count = tender.ai.bid_due_extensions
    days = tender.ai.bid_due_extended_days
    if count:
        times = "once" if count == 1 else f"{count} times"
        note = f"Bid due date extended {times}"
        if days and days > 0:
            note += f" ({days} days in all)"
        return True, note
    original, current = tender.original_closing_at, tender.closing_at
    if (
        original is not None
        and current is not None
        and original.astimezone(IST).date() != current.astimezone(IST).date()
    ):
        return True, "Bid due date revised"
    if tender.has_corrigendum:
        return True, "Corrigendum issued"
    return False, None


class TenderCardResponse(BaseModel):
    """Compact tender representation powering listing cards (Tender247-style)."""

    id: str
    source: SourceId
    portal_tender_id: str | None
    title: str
    organization: str
    state: str | None
    city: str | None
    location_display: str
    category: str
    subcategories: list[SubcategoryTag]
    is_road_related: bool
    status: TenderStatus

    estimated_value_inr: float | None
    estimated_value_display: str
    emd_inr: float | None
    emd_display: str
    amounts_from_documents: bool

    published_at: datetime | None
    closing_at: datetime | None
    closing_at_ist: str | None
    days_left: int | None
    updated_at: datetime
    updated_at_ist: str
    updated_today: bool

    has_corrigendum: bool
    changed: bool
    change_note: str | None
    document_count: int
    source_url: str
    ai_summary: str | None
    brief_ready: bool

    @classmethod
    def from_domain(cls, tender: Tender, *, now: datetime | None = None) -> TenderCardResponse:
        ref = now or datetime.now(UTC)
        live_status = compute_tender_status(tender.closing_at, now=ref)

        days_left: int | None = None
        closing_ist: str | None = None
        if tender.closing_at is not None:
            c_utc = (
                tender.closing_at
                if tender.closing_at.tzinfo is not None
                else tender.closing_at.replace(tzinfo=UTC)
            )
            closing_ist = c_utc.astimezone(IST).strftime("%d-%m-%Y %H:%M IST")
            if live_status == TenderStatus.ACTIVE:
                delta_seconds = (c_utc - ref).total_seconds()
                days_left = max(0, math.ceil(delta_seconds / 86_400))

        u_utc = (
            tender.portal_updated_at
            if tender.portal_updated_at.tzinfo is not None
            else tender.portal_updated_at.replace(tzinfo=UTC)
        )
        u_ist = u_utc.astimezone(IST)
        now_ist = ref.astimezone(IST)

        loc_parts = [p for p in (tender.city, tender.state, tender.country) if p]
        changed, change_note = describe_change(tender)

        return cls(
            id=tender.id,
            source=tender.source,
            portal_tender_id=tender.portal_tender_id,
            title=tender.title,
            organization=tender.organization,
            state=tender.state,
            city=tender.city,
            location_display=", ".join(loc_parts) if loc_parts else "India",
            category=tender.category,
            subcategories=[
                SubcategoryTag(slug=s, label=get_subcategory_label(s)) for s in tender.subcategories
            ],
            is_road_related=tender.is_road_related,
            status=live_status,
            estimated_value_inr=tender.estimated_value_inr,
            estimated_value_display=format_inr_compact(
                tender.estimated_value_inr, tender.estimated_value_raw
            ),
            emd_inr=tender.emd_inr,
            emd_display=format_inr_compact(tender.emd_inr, tender.emd_raw),
            amounts_from_documents=tender.amounts_source == "brief",
            published_at=tender.published_at,
            closing_at=tender.closing_at,
            closing_at_ist=closing_ist,
            days_left=days_left,
            updated_at=tender.portal_updated_at,
            updated_at_ist=u_ist.strftime("%d-%m-%Y"),
            updated_today=(u_ist.date() == now_ist.date()),
            has_corrigendum=tender.has_corrigendum,
            changed=changed,
            change_note=change_note,
            document_count=len(tender.documents),
            source_url=tender.source_url,
            ai_summary=tender.ai.summary,
            brief_ready=tender.ai.brief_generated_at is not None,
        )


class TenderDetailResponse(TenderCardResponse):
    """Full tender details including official PDFs, dates, history, and AI fields."""

    external_node_id: str | None
    keywords_matched: list[str]
    document_fee_inr: float | None
    document_fee_display: str
    pre_bid_meeting_at: datetime | None
    original_closing_at: datetime | None
    technical_opening_at: datetime | None
    documents: list[TenderDocumentResponse]
    change_history: list[TenderChangeEventResponse]
    first_seen_at: datetime
    last_seen_at: datetime
    ai_ready: bool
    text_for_ai: str

    @classmethod
    def from_domain(cls, tender: Tender, *, now: datetime | None = None) -> TenderDetailResponse:
        card = TenderCardResponse.from_domain(tender, now=now)
        return cls(
            **card.model_dump(),
            external_node_id=tender.external_node_id,
            keywords_matched=tender.keywords_matched,
            document_fee_inr=tender.document_fee_inr,
            document_fee_display=format_inr_compact(
                tender.document_fee_inr, tender.document_fee_raw
            ),
            pre_bid_meeting_at=tender.pre_bid_meeting_at,
            original_closing_at=tender.original_closing_at,
            technical_opening_at=tender.technical_opening_at,
            documents=[
                TenderDocumentResponse(kind=d.kind, label=d.label, url=d.url)
                for d in tender.documents
            ],
            change_history=[
                TenderChangeEventResponse(
                    recorded_at=c.recorded_at,
                    field=c.field,
                    old_value=c.old_value,
                    new_value=c.new_value,
                )
                for c in tender.change_history
            ],
            first_seen_at=tender.first_seen_at,
            last_seen_at=tender.last_seen_at,
            ai_ready=tender.ai.summary is not None,
            text_for_ai=tender.text_for_ai,
        )


class FacetOption(BaseModel):
    value: str
    count: int


class CategoryCountResponse(BaseModel):
    slug: str
    label: str
    count: int


class FiltersResponse(BaseModel):
    states: list[FacetOption]
    cities: list[FacetOption]
    sources: list[FacetOption]
    organizations: list[FacetOption]
    subcategories: list[CategoryCountResponse]
    value_min_inr: float | None = None
    value_max_inr: float | None = None
    closing_min: datetime | None = None
    closing_max: datetime | None = None


class StatsResponse(BaseModel):
    total_tenders: int
    active_tenders: int
    expired_tenders: int
    closing_today: int
    closing_within_7_days: int
    updated_today: int
    active_with_corrigendum: int
    active_by_source: dict[str, int] = Field(default_factory=dict)


class ScrapeRunResponse(BaseModel):
    run_id: str
    source: SourceId
    status: ScrapeRunStatus
    started_at: datetime
    finished_at: datetime | None
    pages_fetched: int
    tenders_found: int
    tenders_inserted: int
    tenders_updated: int
    tenders_unchanged: int
    tenders_expired_marked: int
    error_message: str | None
    block_reason: str | None

    @classmethod
    def from_domain(cls, run: ScrapeRun) -> ScrapeRunResponse:
        return cls(**run.model_dump())


class SourceStatusResponse(BaseModel):
    source: SourceId
    name: str
    base_url: str
    portal_type: str
    enabled: bool
    notes: str
    last_run: ScrapeRunResponse | None = None

    @classmethod
    def from_parts(
        cls,
        descriptor: SourceDescriptor,
        last_run: ScrapeRun | None,
    ) -> SourceStatusResponse:
        return cls(
            source=descriptor.source,
            name=descriptor.name,
            base_url=descriptor.base_url,
            portal_type=descriptor.portal_type,
            enabled=descriptor.enabled,
            notes=descriptor.notes,
            last_run=ScrapeRunResponse.from_domain(last_run) if last_run else None,
        )


class ScrapeTriggerRequest(BaseModel):
    max_pages: int | None = Field(default=None, ge=1, le=200)
    fetch_details: bool | None = None


class ExpireStaleResponse(BaseModel):
    marked_expired: int
