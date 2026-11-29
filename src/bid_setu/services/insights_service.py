"""Read side of the AI features: documents, brief, timeline and calendar of one tender."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Literal

from bid_setu.brief.calendar import build_entries, render_ics
from bid_setu.brief.render import render_corrigenda
from bid_setu.brief.service import BriefService
from bid_setu.brief.watchouts import portal_timeline
from bid_setu.core.exceptions import NotFoundError
from bid_setu.db.repositories import DocumentRepository, TenderRepository
from bid_setu.domain.brief import BriefStatus, TenderBrief, Timeline
from bid_setu.domain.documents import TenderDocumentRecord
from bid_setu.domain.models import Tender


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


class InsightsService:
    """Serves stored briefs, timelines and calendars. Never calls the language model."""

    def __init__(
        self,
        *,
        tenders: TenderRepository,
        documents: DocumentRepository,
        briefs: BriefService,
    ) -> None:
        self._tenders = tenders
        self._documents = documents
        self._briefs = briefs

    async def _tender(self, tender_id: str) -> Tender:
        tender = await self._tenders.get_by_id(tender_id)
        if tender is None:
            raise NotFoundError(f"Tender not found: {tender_id}")
        return tender

    async def list_documents(self, tender_id: str) -> tuple[Tender, list[TenderDocumentRecord]]:
        tender = await self._tender(tender_id)
        return tender, await self._documents.list_for_tender(tender.id)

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
