"""Canonical domain models shared across scrapers, repositories, and API."""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime, timedelta, timezone
from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, Field

IST = timezone(timedelta(hours=5, minutes=30))


class SourceId(StrEnum):
    NHIDCL = "nhidcl"
    PMGSY = "pmgsy"
    NHAI = "nhai"
    MORTH = "morth"


class TenderStatus(StrEnum):
    ACTIVE = "active"
    EXPIRED = "expired"
    UNKNOWN = "unknown"


class DocumentKind(StrEnum):
    NIT = "nit"
    RFP = "rfp"
    DCA = "dca"
    SCHEDULES = "schedules"
    DRAWINGS = "drawings"
    CORRIGENDUM = "corrigendum"
    BOQ = "boq"
    OTHER = "other"


class ScrapeRunStatus(StrEnum):
    RUNNING = "running"
    COMPLETED = "completed"
    BLOCKED_CAPTCHA = "blocked_captcha"
    BLOCKED_MAINTENANCE = "blocked_maintenance"
    FAILED = "failed"


class TenderDocument(BaseModel):
    kind: DocumentKind
    label: str
    url: str


class TenderChangeEvent(BaseModel):
    recorded_at: datetime
    field: str
    old_value: str | None = None
    new_value: str | None = None


class TenderAiFields(BaseModel):
    """What bid-setu adds to a tender after reading its documents.

    `summary` is the five-line brief shown on cards and `search_text` is the brief's text that the
    tender search looks into. `embedding*` and `processed_at` are older reserved fields.
    """

    summary: str | None = None
    search_text: str | None = None
    brief_generated_at: datetime | None = None
    brief_signature: str | None = None
    bid_due_extensions: int | None = None
    bid_due_extended_days: int | None = None
    embedding: list[float] | None = None
    embedding_model: str | None = None
    processed_at: datetime | None = None


def make_tender_id(source: SourceId | str, source_key: str) -> str:
    """Create a deterministic, URL-safe tender ID from (source, source_key)."""
    normalized = f"{str(source).strip().lower()}:{source_key.strip()}"
    digest = hashlib.sha256(normalized.encode("utf-8")).hexdigest()[:16]
    return f"tnd_{digest}"


def compute_tender_status(
    closing_at: datetime | None,
    *,
    now: datetime | None = None,
) -> TenderStatus:
    """Determine active/expired/unknown from UTC closing timestamp."""
    if closing_at is None:
        return TenderStatus.UNKNOWN
    ref = now or datetime.now(UTC)
    target = closing_at if closing_at.tzinfo is not None else closing_at.replace(tzinfo=UTC)
    return TenderStatus.ACTIVE if target > ref else TenderStatus.EXPIRED


def compute_content_hash(payload: dict) -> str:
    """Stable SHA-256 over canonicalized tender fields for change detection."""
    encoded = json.dumps(payload, sort_keys=True, default=str, ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def format_inr_compact(amount: float | None, fallback_raw: str | None = None) -> str:
    """Format INR value for display cards (e.g., '₹ 1.61 Cr.', '₹ 88.13 Lakh', or 'Refer Docs')."""
    if amount is not None:
        if amount >= 1e7:
            return f"₹ {amount / 1e7:.2f} Cr."
        if amount >= 1e5:
            return f"₹ {amount / 1e5:.2f} Lakh"
        return f"₹ {amount:,.0f}"
    if fallback_raw and fallback_raw.strip():
        return fallback_raw.strip()
    return "Refer Docs"


class Tender(BaseModel):
    """Canonical tender record stored in MongoDB `tenders` collection."""

    id: str = Field(..., description="Deterministic URL-safe ID (tnd_<16hex>)")
    source: SourceId
    source_key: str = Field(..., min_length=1, description="Stable per-source unique key")
    portal_tender_id: str | None = Field(
        default=None,
        description="Official tender ID as published on the portal (e.g., 2026_NHIDC_926968_1)",
    )
    external_node_id: str | None = Field(
        default=None,
        description="Internal CMS/portal node ID when exposed (e.g., Drupal node id)",
    )

    title: str
    organization: str
    state: str | None = None
    city: str | None = None
    country: str = "India"

    category: str = "other"
    subcategories: list[str] = Field(default_factory=list)
    keywords_matched: list[str] = Field(default_factory=list)
    is_road_related: bool = False

    status: TenderStatus = TenderStatus.UNKNOWN

    estimated_value_inr: float | None = None
    estimated_value_raw: str | None = None
    emd_inr: float | None = None
    emd_raw: str | None = None
    document_fee_inr: float | None = None
    document_fee_raw: str | None = None
    amounts_source: Literal["brief"] | None = Field(
        default=None,
        description="Set to 'brief' when the amounts were read from the tender documents.",
    )

    published_at: datetime | None = None
    pre_bid_meeting_at: datetime | None = None
    original_closing_at: datetime | None = None
    closing_at: datetime | None = None
    closing_at_raw: str | None = None
    technical_opening_at: datetime | None = None
    has_corrigendum: bool = False

    source_url: str
    documents: list[TenderDocument] = Field(default_factory=list)

    text_for_ai: str = ""
    ai: TenderAiFields = Field(default_factory=TenderAiFields)

    content_hash: str
    first_seen_at: datetime
    last_seen_at: datetime
    portal_updated_at: datetime
    change_history: list[TenderChangeEvent] = Field(default_factory=list)


class RawPage(BaseModel):
    """Fetched HTML/JSON snapshot archived in MongoDB `raw_pages` collection."""

    source: SourceId
    url: str
    page_kind: Literal["listing", "detail"]
    http_status: int
    content_sha256: str
    html: str
    fetched_at: datetime
    run_id: str


class ScrapeRun(BaseModel):
    """Audit record for a single source scrape run in `scrape_runs` collection."""

    run_id: str
    source: SourceId
    status: ScrapeRunStatus
    started_at: datetime
    finished_at: datetime | None = None
    pages_fetched: int = 0
    tenders_found: int = 0
    tenders_inserted: int = 0
    tenders_updated: int = 0
    tenders_unchanged: int = 0
    tenders_expired_marked: int = 0
    error_message: str | None = None
    block_reason: str | None = None
