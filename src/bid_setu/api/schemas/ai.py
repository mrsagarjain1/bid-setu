"""Request and response schemas for the brief, timeline, ask, search and ingest endpoints."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

from bid_setu.domain.brief import (
    BriefDocument,
    BriefStatus,
    CorrigendumFact,
    TenderFacts,
    Timeline,
    WatchOut,
)
from bid_setu.domain.documents import (
    DocumentStatus,
    IngestRun,
    IngestRunStatus,
    TenderDocumentRecord,
)
from bid_setu.domain.models import DocumentKind

BriefSize = Literal["five_line", "one_page", "full"]


class BriefResponse(BaseModel):
    """The brief of one tender. `size` decides how much of it is included."""

    tender_id: str
    status: BriefStatus
    size: BriefSize
    message: str | None = None
    generated_at: datetime | None = None
    model: str | None = None
    five_line: str | None = None
    one_page_markdown: str | None = None
    full_markdown: str | None = None
    watch_outs: list[WatchOut] | None = None
    timeline: Timeline | None = None
    facts: TenderFacts | None = None
    corrigenda: list[CorrigendumFact] | None = None
    documents: list[BriefDocument] | None = None
    facts_total: int = 0
    facts_verified: int = 0


class TimelineResponse(BaseModel):
    tender_id: str
    status: BriefStatus
    source: Literal["brief", "portal"]
    message: str | None = None
    timeline: Timeline


class DocumentStatusResponse(BaseModel):
    id: str
    kind: DocumentKind
    label: str
    url: str
    order_index: int
    corrigendum_no: int | None
    status: DocumentStatus
    error: str | None
    page_count: int | None
    ocr_page_count: int
    unread_page_count: int
    chunk_count: int
    size_bytes: int | None
    processed_at: datetime | None
    file_available: bool = Field(
        default=False,
        description="True when the PDF is stored on the server and can be opened from `/file`.",
    )

    @classmethod
    def from_domain(
        cls, record: TenderDocumentRecord, *, file_available: bool = False
    ) -> DocumentStatusResponse:
        return cls(
            id=record.id,
            kind=record.kind,
            label=record.label,
            url=record.url,
            order_index=record.order_index,
            corrigendum_no=record.corrigendum_no,
            status=record.status,
            error=record.error,
            page_count=record.page_count,
            ocr_page_count=len(record.ocr_pages),
            unread_page_count=len(record.unread_pages),
            chunk_count=record.chunk_count,
            size_bytes=record.size_bytes,
            processed_at=record.processed_at,
            file_available=file_available,
        )


class DocumentPageResponse(BaseModel):
    """The text that was read from one page of a document. Page numbers start at 1."""

    tender_id: str
    doc_id: str
    label: str
    kind: DocumentKind
    page_no: int
    page_count: int
    text: str
    from_ocr: bool = Field(description="True when the text came from OCR, so check exact figures.")
    unread: bool = Field(description="True when this page was not read (the text is empty).")


class AskRequest(BaseModel):
    question: str = Field(min_length=3, max_length=4000)


class GlobalAskRequest(AskRequest):
    tender_ids: list[str] | None = Field(
        default=None,
        max_length=200,
        description="Limit the question to these tenders (ids or portal ids). Empty means all.",
    )


class SearchRequest(BaseModel):
    query: str = Field(min_length=3, max_length=4000)
    tender_ids: list[str] | None = Field(default=None, max_length=200)
    top_k: int | None = Field(default=None, ge=1, le=30)


class BriefGenerateRequest(BaseModel):
    force: bool = Field(
        default=False,
        description="Make the brief again even when the documents have not changed.",
    )


class IngestTriggerRequest(BaseModel):
    tender_ids: list[str] | None = Field(
        default=None,
        max_length=200,
        description="Tenders to read (ids or portal ids). Empty means the next active tenders.",
    )
    limit: int = Field(
        default=10,
        ge=1,
        le=200,
        description="How many active tenders to read when no ids are given (closing soonest first).",
    )
    force: bool = Field(
        default=False, description="Download and read the documents again, and remake the briefs."
    )
    make_briefs: bool = Field(
        default=True, description="Make a brief for each tender once its documents are read."
    )


class IngestRunResponse(BaseModel):
    run_id: str
    status: IngestRunStatus
    started_at: datetime
    finished_at: datetime | None
    force: bool
    make_briefs: bool
    tenders_total: int
    tenders_done: int
    documents_new: int
    documents_updated: int
    documents_unchanged: int
    documents_failed: int
    chunks_written: int
    ocr_pages: int
    briefs_generated: int
    briefs_failed: int
    errors: list[str]
    error_message: str | None

    @classmethod
    def from_domain(cls, run: IngestRun) -> IngestRunResponse:
        data = run.model_dump()
        data.pop("tender_ids", None)
        return cls(**data)
