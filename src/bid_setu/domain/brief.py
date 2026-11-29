"""Models for the verified-facts layer, the date timeline and the tender brief (summary).

Every fact keeps the document, the PDF page and the exact quote it came from, plus the result of
the code check that the quote really is on that page.
"""

from __future__ import annotations

from datetime import date, datetime
from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, Field, computed_field

from bid_setu.domain.models import DocumentKind


class DateEvent(StrEnum):
    INVITATION = "invitation"
    QUERIES_DEADLINE = "queries_deadline"
    PREBID_MEETING = "prebid_meeting"
    AUTHORITY_REPLY = "authority_reply"
    BID_DOC_REQUEST_DEADLINE = "bid_doc_request_deadline"
    BID_DUE = "bid_due"
    TECHNICAL_OPENING = "technical_opening"
    FINANCIAL_OPENING = "financial_opening"
    PHYSICAL_SUBMISSION = "physical_submission"
    OTHER = "other"


EVENT_LABELS: dict[DateEvent, str] = {
    DateEvent.INVITATION: "Tender invited",
    DateEvent.QUERIES_DEADLINE: "Last date for queries",
    DateEvent.PREBID_MEETING: "Pre-bid meeting",
    DateEvent.AUTHORITY_REPLY: "Authority replies to queries by",
    DateEvent.BID_DOC_REQUEST_DEADLINE: "Last date to request the bid document",
    DateEvent.BID_DUE: "Bid due",
    DateEvent.TECHNICAL_OPENING: "Technical bids opened",
    DateEvent.FINANCIAL_OPENING: "Financial bids opened",
    DateEvent.PHYSICAL_SUBMISSION: "Physical documents due",
    DateEvent.OTHER: "Other date",
}

# Events that carry a deadline or meeting people must act on, in the order they happen.
DEADLINE_EVENTS: tuple[DateEvent, ...] = (
    DateEvent.QUERIES_DEADLINE,
    DateEvent.PREBID_MEETING,
    DateEvent.AUTHORITY_REPLY,
    DateEvent.BID_DOC_REQUEST_DEADLINE,
    DateEvent.BID_DUE,
    DateEvent.PHYSICAL_SUBMISSION,
    DateEvent.TECHNICAL_OPENING,
    DateEvent.FINANCIAL_OPENING,
)


class FactSource(BaseModel):
    """Where a fact comes from and whether the quote was found on that page."""

    doc_id: str | None = None
    doc_kind: DocumentKind | None = None
    doc_label: str | None = None
    page: int | None = None
    quote: str = ""
    verified: bool = False
    verification: str = "unchecked"
    from_ocr: bool = False
    url: str | None = None


class TextFact(BaseModel):
    value: str
    source: FactSource


class AmountFact(BaseModel):
    value_inr: int
    source: FactSource


class NumberFact(BaseModel):
    value: float
    source: FactSource


class DateFact(BaseModel):
    event: DateEvent
    label: str
    at: datetime | None = None
    has_time: bool = True
    note: str | None = None
    derived: bool = False
    source: FactSource | None = None


class EligibilityItem(BaseModel):
    kind: str
    title: str
    text: str
    amount_inr: int | None = None
    source: FactSource


class TermItem(BaseModel):
    kind: str
    text: str
    source: FactSource


class FormItem(BaseModel):
    name: str
    source: FactSource


class NotableItem(BaseModel):
    text: str
    why: str
    source: FactSource


class TenderFacts(BaseModel):
    """Facts read from the NIT and RFP of one tender."""

    short_name: TextFact | None = None
    work: TextFact | None = None
    mode: TextFact | None = None
    estimated_cost: AmountFact | None = None
    bid_security: AmountFact | None = None
    document_fee: AmountFact | None = None
    completion_months: NumberFact | None = None
    maintenance_months: NumberFact | None = None
    bid_validity_days: NumberFact | None = None
    submission: TextFact | None = None
    key_dates: list[DateFact] = Field(default_factory=list)
    eligibility: list[EligibilityItem] = Field(default_factory=list)
    terms: list[TermItem] = Field(default_factory=list)
    forms: list[FormItem] = Field(default_factory=list)
    notable: list[NotableItem] = Field(default_factory=list)


class CorrigendumChange(BaseModel):
    field: DateEvent
    label: str
    old_at: datetime | None = None
    new_at: datetime | None = None
    has_time: bool = True
    summary: str = ""
    source: FactSource


class CorrigendumNote(BaseModel):
    """A change in a corrigendum that is not a date (for example a revised eligibility clause)."""

    summary: str
    source: FactSource


class CorrigendumFact(BaseModel):
    doc_id: str
    doc_label: str
    number: int | None = None
    issued_on: date | None = None
    unreadable: bool = False
    note: str | None = None
    changes: list[CorrigendumChange] = Field(default_factory=list)
    notes: list[CorrigendumNote] = Field(default_factory=list)


class TimelineChange(BaseModel):
    corrigendum_no: int | None = None
    corrigendum_label: str
    issued_on: date | None = None
    old_at: datetime | None = None
    new_at: datetime | None = None
    source: FactSource


class TimelineEvent(BaseModel):
    event: DateEvent
    label: str
    original_at: datetime | None = None
    current_at: datetime | None = None
    has_time: bool = True
    derived: bool = False
    note: str | None = None
    changes: list[TimelineChange] = Field(default_factory=list)
    source: FactSource | None = None

    @computed_field  # type: ignore[prop-decorator]
    @property
    def changed(self) -> bool:
        return bool(self.changes)


class TimelineConflict(BaseModel):
    event: DateEvent
    corrigendum_no: int | None = None
    corrigendum_label: str
    quoted_at: datetime | None = None
    expected_at: datetime | None = None
    message: str
    source: FactSource


class Timeline(BaseModel):
    events: list[TimelineEvent] = Field(default_factory=list)
    conflicts: list[TimelineConflict] = Field(default_factory=list)
    bid_due_extensions: int = 0
    bid_due_extended_days: int | None = None

    def get(self, event: DateEvent) -> TimelineEvent | None:
        for item in self.events:
            if item.event == event:
                return item
        return None


class WatchOut(BaseModel):
    severity: Literal["info", "warning"] = "info"
    code: str
    message: str
    sources: list[FactSource] = Field(default_factory=list)


class BriefStatus(StrEnum):
    READY = "ready"
    STALE = "stale"
    NOT_READY = "not_ready"


class BriefDocument(BaseModel):
    """A document the brief was made from."""

    token: str
    doc_id: str
    kind: DocumentKind
    label: str
    url: str
    page_count: int | None = None
    pages_read: int = 0
    from_ocr: bool = False
    sha256: str | None = None


class TenderBrief(BaseModel):
    """The stored brief of one tender (the "AI Summary")."""

    tender_id: str
    generated_at: datetime
    model: str
    prompt_version: str
    input_signature: str
    documents: list[BriefDocument] = Field(default_factory=list)
    facts: TenderFacts
    corrigenda: list[CorrigendumFact] = Field(default_factory=list)
    timeline: Timeline
    watch_outs: list[WatchOut] = Field(default_factory=list)
    five_line: str
    one_page_markdown: str
    search_text: str = ""
    facts_total: int = 0
    facts_verified: int = 0
    usage: dict[str, int] = Field(default_factory=dict)
