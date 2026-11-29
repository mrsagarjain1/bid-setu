"""Read side of the AI features: documents, brief, timeline and calendar of one tender."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from bid_setu.brief.calendar import build_entries, render_ics
from bid_setu.brief.render import render_corrigenda
from bid_setu.brief.service import BriefService
from bid_setu.brief.watchouts import portal_timeline
from bid_setu.core.exceptions import NotFoundError
from bid_setu.db.repositories import DocumentRepository, PageRepository, TenderRepository
from bid_setu.domain.brief import BriefStatus, TenderBrief, Timeline
from bid_setu.domain.documents import (
    DocumentStatus,
    TenderDocumentRecord,
    document_file_path,
)
from bid_setu.domain.models import Tender

_STORED_FILE_STATUSES = frozenset(
    {DocumentStatus.DOWNLOADED, DocumentStatus.EXTRACTED, DocumentStatus.CHUNKED}
)
"""A file is only offered for viewing once the document was downloaded and read without failing."""


@dataclass(frozen=True)
class BriefView:
    tender: Tender
    status: BriefStatus
    brief: TenderBrief | None
    full_markdown: str | None


@dataclass(frozen=True)
class TimelineView:
    tender: Tender
    status: BriefStatus
    timeline: Timeline
    source: Literal["brief", "portal"]
    brief: TenderBrief | None = None


@dataclass(frozen=True)
class CalendarFile:
    tender: Tender
    ics: str
    event_count: int


@dataclass(frozen=True)
class DocumentFile:
    tender: Tender
    record: TenderDocumentRecord
    path: Path


@dataclass(frozen=True)
class DocumentPageView:
    tender: Tender
    record: TenderDocumentRecord
    page_no: int
    text: str
    from_ocr: bool
    unread: bool


class InsightsService:
    """Serves stored briefs, timelines, calendars and documents. Never calls the language model."""

    def __init__(
        self,
        *,
        tenders: TenderRepository,
        documents: DocumentRepository,
        pages: PageRepository,
        briefs: BriefService,
        data_dir: Path,
    ) -> None:
        self._tenders = tenders
        self._documents = documents
        self._pages = pages
        self._briefs = briefs
        self._data_dir = data_dir

    async def _tender(self, tender_id: str) -> Tender:
        tender = await self._tenders.get_by_id(tender_id)
        if tender is None:
            raise NotFoundError(f"Tender not found: {tender_id}")
        return tender

    async def list_documents(self, tender_id: str) -> tuple[Tender, list[TenderDocumentRecord]]:
        tender = await self._tender(tender_id)
        return tender, await self._documents.list_for_tender(tender.id)

    def _file_path(self, tender: Tender, record: TenderDocumentRecord) -> Path:
        return document_file_path(self._data_dir, tender.id, record.id)

    async def stored_files(
        self, tender: Tender, records: list[TenderDocumentRecord]
    ) -> dict[str, bool]:
        """For each document id: is its PDF stored on this server and ready to be shown?"""
        paths = {
            r.id: self._file_path(tender, r) for r in records if r.status in _STORED_FILE_STATUSES
        }

        def check() -> dict[str, bool]:
            return {doc_id: path.is_file() for doc_id, path in paths.items()}

        found = await asyncio.to_thread(check)
        return {r.id: found.get(r.id, False) for r in records}

    async def _document(self, tender_id: str, doc_id: str) -> tuple[Tender, TenderDocumentRecord]:
        tender = await self._tender(tender_id)
        record = await self._documents.get(doc_id)
        if record is None or record.tender_id != tender.id:
            raise NotFoundError(f"Document not found: {doc_id}")
        return tender, record

    async def get_document_file(self, tender_id: str, doc_id: str) -> DocumentFile:
        """The stored PDF of one document, or NotFoundError when it is not kept here."""
        tender, record = await self._document(tender_id, doc_id)
        path = self._file_path(tender, record)
        root = (self._data_dir / "documents").resolve()
        stored = (
            record.status in _STORED_FILE_STATUSES
            and path.is_relative_to(root)
            and await asyncio.to_thread(path.is_file)
        )
        if not stored:
            raise NotFoundError(
                "The PDF of this document is not stored on the server. "
                "Open it from the portal link instead."
            )
        return DocumentFile(tender=tender, record=record, path=path)

    async def get_document_page(
        self, tender_id: str, doc_id: str, page_no: int
    ) -> DocumentPageView:
        """The text that was read from one page of a document (page numbers start at 1)."""
        tender, record = await self._document(tender_id, doc_id)
        if record.page_count is None or record.status not in _STORED_FILE_STATUSES:
            raise NotFoundError("This document has not been read yet.")
        if page_no < 1 or page_no > record.page_count:
            raise NotFoundError(
                f"Page {page_no} does not exist. This document has {record.page_count} pages."
            )
        stored = (await self._pages.get_pages(record.id, [page_no])).get(page_no)
        return DocumentPageView(
            tender=tender,
            record=record,
            page_no=page_no,
            text=stored.text if stored is not None else "",
            from_ocr=(stored.ocr if stored is not None else False) or page_no in record.ocr_pages,
            unread=page_no in record.unread_pages,
        )

    async def get_brief(self, tender_id: str) -> BriefView:
        tender = await self._tender(tender_id)
        status, brief = await self._briefs.state_of(tender.id)
        full = None
        if brief is not None:
            full = brief.one_page_markdown.rstrip() + "\n\n" + render_corrigenda(brief.corrigenda)
            full = full.rstrip() + "\n"
        return BriefView(tender=tender, status=status, brief=brief, full_markdown=full)

    async def get_timeline(self, tender_id: str) -> TimelineView:
        tender = await self._tender(tender_id)
        status, brief = await self._briefs.state_of(tender.id)
        if brief is not None:
            return TimelineView(
                tender=tender,
                status=status,
                timeline=brief.timeline,
                source="brief",
                brief=brief,
            )
        return TimelineView(
            tender=tender,
            status=BriefStatus.NOT_READY,
            timeline=portal_timeline(tender),
            source="portal",
        )

    async def build_calendar(self, tender_id: str) -> CalendarFile:
        view = await self.get_timeline(tender_id)
        name = None
        stamp = datetime.now(UTC)
        brief = view.brief
        if brief is not None and brief.facts.short_name and brief.facts.short_name.source.verified:
            name = brief.facts.short_name.value
        entries = build_entries(view.tender, view.timeline, name=name)
        if not entries:
            raise NotFoundError("No dates are available for this tender yet.")
        title = view.tender.portal_tender_id or view.tender.id
        ics = render_ics(entries, calendar_name=f"Tender deadlines: {title}", stamp=stamp)
        return CalendarFile(tender=view.tender, ics=ics, event_count=len(entries))
