"""Builds, stores and serves the brief (AI Summary) of a tender.

Reading is split in two model calls that run together: one over the NIT and RFP for the facts, and
one over the corrigenda for date changes. Everything the model returns is checked against the
stored page text, and the timeline, warnings and wording of the brief are made by code.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from bid_setu.brief.facts import (
    build_corrigenda,
    build_facts,
    count_sources,
    downgrade_implausible,
)
from bid_setu.brief.render import (
    build_search_text,
    render_five_line,
    render_one_page,
    trusted_corrigenda,
    trusted_facts,
)
from bid_setu.brief.schemas import RawCore, RawCorrigenda
from bid_setu.brief.timeline import build_timeline
from bid_setu.brief.verify import DocumentText, SourceVerifier
from bid_setu.brief.watchouts import DocumentCoverage, add_portal_dates, build_watch_outs
from bid_setu.core.config import Settings
from bid_setu.core.exceptions import (
    ConflictError,
    LlmError,
    LlmNotConfiguredError,
    NotFoundError,
    ValidationAppError,
)
from bid_setu.db.repositories import (
    BriefRepository,
    DocumentRepository,
    PageRepository,
    TenderRepository,
)
from bid_setu.domain.brief import (
    EVENT_LABELS,
    BriefDocument,
    BriefStatus,
    CorrigendumFact,
    TenderBrief,
    TenderFacts,
    WatchOut,
)
from bid_setu.domain.documents import (
    PIPELINE_VERSION,
    DocumentStatus,
    PageText,
    TenderDocumentRecord,
)
from bid_setu.domain.formatting import CRORE
from bid_setu.domain.models import DocumentKind, Tender
from bid_setu.llm.client import JsonLlm, LlmUsage
from bid_setu.llm.prompts import (
    CORE_SYSTEM,
    CORRIGENDA_SYSTEM,
    PROMPT_VERSION,
    core_user_prompt,
    corrigenda_user_prompt,
    render_document,
)

logger = logging.getLogger(__name__)

CORE_KINDS = (DocumentKind.NIT, DocumentKind.RFP)
FALLBACK_KINDS = (DocumentKind.OTHER, DocumentKind.BOQ)
MAX_CORRIGENDA_READ = 15
PROMPT_OVERHEAD_TOKENS = 6_000
MIN_TEXT_CHARS = 40
CORE_MAX_OUTPUT_TOKENS = 48_000
CORRIGENDA_MAX_OUTPUT_TOKENS = 24_000


def estimate_tokens(text: str) -> int:
    """A cautious estimate of the tokens in a text (English with many numbers)."""
    return len(text) // 3 + 1


def compute_input_signature(
    records: list[TenderDocumentRecord],
    *,
    model: str,
    max_input_tokens: int,
    max_corrigendum_pages: int,
) -> str:
    """Changes whenever a document, the model, the prompts or the reading limits change."""
    parts = [
        f"{r.id}:{r.content_sha256 or ''}:{r.pipeline_version}"
        for r in sorted(records, key=lambda r: r.id)
    ]
    parts.append(f"prompt={PROMPT_VERSION}|pipeline={PIPELINE_VERSION}|model={model}")
    parts.append(f"limits={max_input_tokens}|{max_corrigendum_pages}")
    return hashlib.sha256("\n".join(parts).encode()).hexdigest()


def usable_records(records: list[TenderDocumentRecord]) -> list[TenderDocumentRecord]:
    """Documents that have been read and have pages (drawings and failed files are left out)."""
    return [r for r in records if r.status == DocumentStatus.CHUNKED and (r.page_count or 0) > 0]


def split_documents(
    records: list[TenderDocumentRecord],
) -> tuple[list[TenderDocumentRecord], list[TenderDocumentRecord]]:
    """(documents for the facts call, corrigenda), each in listing order."""
    usable = usable_records(records)
    core = [r for r in usable if r.kind in CORE_KINDS]
    if not core:
        core = [r for r in usable if r.kind in FALLBACK_KINDS]
    corrigenda = [r for r in usable if r.kind == DocumentKind.CORRIGENDUM]
    corrigenda.sort(
        key=lambda r: (r.corrigendum_no if r.corrigendum_no is not None else 10**6, r.order_index)
    )
    return core, corrigenda


def _kind_rank(kind: DocumentKind) -> int:
    return {DocumentKind.NIT: 0, DocumentKind.RFP: 1}.get(kind, 2)


@dataclass
class PreparedDocument:
    token: str
    record: TenderDocumentRecord
    all_pages: dict[int, str]
    shown: list[tuple[int, str]]

    @property
    def cut(self) -> bool:
        return len(self.shown) < sum(1 for text in self.all_pages.values() if text.strip())


def _text_pages(pages: dict[int, PageText]) -> dict[int, str]:
    return {number: page.text for number, page in sorted(pages.items())}


def prepare_core_documents(
    records: list[TenderDocumentRecord],
    pages_by_doc: dict[str, dict[int, PageText]],
    *,
    budget_tokens: int,
    first_token: int = 1,
) -> list[PreparedDocument]:
    """Choose the pages of the NIT and RFP shown to the model so that they fit the token budget.

    The NIT comes first, then the RFP. When everything does not fit, the later pages of the later
    documents are dropped first. Every document keeps at least its first two pages.
    """
    ordered = sorted(records, key=lambda r: (_kind_rank(r.kind), r.order_index))
    remaining = budget_tokens - PROMPT_OVERHEAD_TOKENS
    prepared: list[PreparedDocument] = []
    for offset, record in enumerate(ordered):
        all_pages = _text_pages(pages_by_doc.get(record.id, {}))
        with_text = [(n, t) for n, t in all_pages.items() if t.strip()]
        shown: list[tuple[int, str]] = []
        used = 0
        for number, text in with_text:
            cost = estimate_tokens(text) + 8
            if used + cost > remaining and len(shown) >= 2:
                break
            shown.append((number, text))
            used += cost
        remaining -= used
        prepared.append(
            PreparedDocument(
                token=f"D{first_token + offset}",
                record=record,
                all_pages=all_pages,
                shown=shown,
            )
        )
    return prepared


def prepare_corrigenda_documents(
    records: list[TenderDocumentRecord],
    pages_by_doc: dict[str, dict[int, PageText]],
    *,
    first_token: int,
    max_pages: int,
) -> list[PreparedDocument]:
    """The first pages of each corrigendum (the dates are on the first pages)."""
    prepared: list[PreparedDocument] = []
    for offset, record in enumerate(records[:MAX_CORRIGENDA_READ]):
        all_pages = _text_pages(pages_by_doc.get(record.id, {}))
        shown = [(n, t) for n, t in all_pages.items() if t.strip()][:max_pages]
        prepared.append(
            PreparedDocument(
                token=f"D{first_token + offset}",
                record=record,
                all_pages=all_pages,
                shown=shown,
            )
        )
    return prepared


def has_readable_text(document: PreparedDocument) -> bool:
    return sum(len(text.strip()) for _, text in document.shown) >= MIN_TEXT_CHARS


def document_text_for_prompt(document: PreparedDocument) -> str:
    record = document.record
    label = record.label.strip() or record.kind.value.upper()
    title = (
        label if record.kind.value in label.casefold() else f"{label} ({record.kind.value.upper()})"
    )
    note = ""
    if document.cut:
        note = f"only {len(document.shown)} of its pages are shown"
    return render_document(
        document.token,
        title,
        document.shown,
        total_pages=record.page_count or len(document.all_pages),
        note=note,
    )


def amounts_for_write_back(facts: TenderFacts) -> dict[str, int | None]:
    """Amounts from verified facts that are safe to write onto the tender card."""
    stated_cost = facts.estimated_cost.value_inr if facts.estimated_cost else None
    security = facts.bid_security.value_inr if facts.bid_security else None
    fee = facts.document_fee.value_inr if facts.document_fee else None
    cost = (
        stated_cost if stated_cost is not None and 1_000 <= stated_cost <= 100_000 * CRORE else None
    )
    if security is not None:
        # Compared with the cost as stated, even when the cost itself looks wrong: two amounts that
        # contradict each other are both left out.
        ceiling = stated_cost if stated_cost is not None else 100_000 * CRORE
        if not 0 < security <= ceiling:
            security = None
    if fee is not None and not 0 < fee <= CRORE:
        fee = None
    return {"estimated_value_inr": cost, "emd_inr": security, "document_fee_inr": fee}


@dataclass
class BriefResult:
    brief: TenderBrief
    regenerated: bool
    amounts_written: dict[str, Any] = field(default_factory=dict)


class BriefService:
    """Generates the brief of a tender from its stored documents, and serves stored briefs."""

    def __init__(
        self,
        *,
        settings: Settings,
        llm: JsonLlm,
        tenders: TenderRepository,
        documents: DocumentRepository,
        pages: PageRepository,
        briefs: BriefRepository,
    ) -> None:
        self._settings = settings
        self._llm = llm
        self._tenders = tenders
        self._documents = documents
        self._pages = pages
        self._briefs = briefs
        self._busy: set[str] = set()

    @property
    def llm_configured(self) -> bool:
        return self._llm.configured

    def _signature(self, records: list[TenderDocumentRecord]) -> str:
        return compute_input_signature(
            usable_records(records),
            model=self._llm.model,
            max_input_tokens=self._settings.brief_max_input_tokens,
            max_corrigendum_pages=self._settings.brief_max_corrigendum_pages,
        )

    async def get_brief(self, tender_id: str) -> TenderBrief | None:
        return await self._briefs.get(tender_id)

    async def state_of(self, tender_id: str) -> tuple[BriefStatus, TenderBrief | None]:
        """Whether the stored brief is up to date with the documents currently read."""
        brief = await self._briefs.get(tender_id)
        if brief is None:
            return BriefStatus.NOT_READY, None
        records = await self._documents.list_for_tender(tender_id)
        if brief.input_signature == self._signature(records):
            return BriefStatus.READY, brief
        return BriefStatus.STALE, brief

    async def generate(self, tender_id: str, *, force: bool = False) -> BriefResult:
        """Make the brief of a tender, or return the stored one when nothing has changed."""
        tender = await self._tenders.get_by_id(tender_id)
        if tender is None:
            raise NotFoundError(f"Tender not found: {tender_id}")
        if tender.id in self._busy:
            raise ConflictError("A brief for this tender is already being made.")
        self._busy.add(tender.id)
        try:
            return await self._generate(tender, force=force)
        finally:
            self._busy.discard(tender.id)

    async def _generate(self, tender: Tender, *, force: bool) -> BriefResult:
        records = await self._documents.list_for_tender(tender.id)
        core_records, corrigendum_records = split_documents(records)
        if not core_records:
            raise ValidationAppError(
                "No readable NIT or RFP is stored for this tender yet. Read its documents first."
            )

        signature = self._signature(records)
        stored = await self._briefs.get(tender.id)
        if stored is not None and stored.input_signature == signature and not force:
            return BriefResult(brief=stored, regenerated=False)
        if not self._llm.configured:
            raise LlmNotConfiguredError(
                "The language model is not configured. Set AWS_BEARER_TOKEN_BEDROCK in .env."
            )

        wanted = [*core_records, *corrigendum_records]
        loaded = await asyncio.gather(*(self._pages.get_document_pages(r.id) for r in wanted))
        pages_by_doc = {r.id: pages for r, pages in zip(wanted, loaded, strict=True)}

        core_docs = prepare_core_documents(
            core_records,
            pages_by_doc,
            budget_tokens=self._settings.brief_max_input_tokens,
        )
        corrigendum_docs = prepare_corrigenda_documents(
            corrigendum_records,
            pages_by_doc,
            first_token=len(core_docs) + 1,
            max_pages=self._settings.brief_max_corrigendum_pages,
        )
        readable_corrigenda = [d for d in corrigendum_docs if has_readable_text(d)]
        unreadable_corrigenda = [d for d in corrigendum_docs if not has_readable_text(d)]

        verifier = SourceVerifier(
            [
                DocumentText(
                    token=d.token,
                    doc_id=d.record.id,
                    kind=d.record.kind,
                    label=d.record.label,
                    url=d.record.url,
                    pages=d.all_pages,
                    ocr_pages=frozenset(d.record.ocr_pages),
                )
                for d in [*core_docs, *corrigendum_docs]
            ]
        )

        core_prompt = core_user_prompt(
            tender.title,
            tender.portal_tender_id,
            "\n\n".join(document_text_for_prompt(d) for d in core_docs),
        )

        async def run_core():
            return await self._llm.complete_json(
                system=CORE_SYSTEM,
                user=core_prompt,
                schema=RawCore,
                effort=self._settings.llm_extraction_reasoning_effort,
                max_output_tokens=CORE_MAX_OUTPUT_TOKENS,
                label=f"brief-core {tender.id}",
            )

        async def run_corrigenda():
            if not readable_corrigenda:
                return None
            return await self._llm.complete_json(
                system=CORRIGENDA_SYSTEM,
                user=corrigenda_user_prompt(
                    tender.title,
                    "\n\n".join(document_text_for_prompt(d) for d in readable_corrigenda),
                ),
                schema=RawCorrigenda,
                effort=self._settings.llm_extraction_reasoning_effort,
                max_output_tokens=CORRIGENDA_MAX_OUTPUT_TOKENS,
                label=f"brief-corrigenda {tender.id}",
            )

        core_result, corrigenda_result = await asyncio.gather(
            run_core(), run_corrigenda(), return_exceptions=True
        )
        if isinstance(core_result, BaseException):
            raise core_result
        corrigenda_failed = False
        if isinstance(corrigenda_result, BaseException):
            if not isinstance(corrigenda_result, LlmError):
                raise corrigenda_result
            logger.warning("Corrigenda call failed for %s: %s", tender.id, corrigenda_result)
            corrigenda_failed = True
            corrigenda_result = None

        usage = LlmUsage()
        usage.add(core_result.usage)
        if corrigenda_result is not None:
            usage.add(corrigenda_result.usage)

        facts = downgrade_implausible(build_facts(core_result.data, verifier))
        corrigenda: list[CorrigendumFact] = (
            build_corrigenda(corrigenda_result.data, verifier) if corrigenda_result else []
        )
        corrigenda = self._complete_corrigenda(
            corrigenda, readable_corrigenda, unreadable_corrigenda, failed=corrigenda_failed
        )

        total, verified = count_sources(facts, corrigenda)
        good_facts = trusted_facts(facts)
        good_corrigenda = trusted_corrigenda(corrigenda)
        timeline = build_timeline(good_facts, good_corrigenda)
        from_portal = add_portal_dates(timeline, tender)

        coverage = self._coverage([*core_docs, *corrigendum_docs])
        watch_outs = build_watch_outs(
            tender=tender,
            all_facts=facts,
            all_corrigenda=corrigenda,
            timeline=timeline,
            coverage=coverage,
            facts_verified=verified,
            facts_total=total,
            corrigenda_failed=corrigenda_failed,
        )
        if from_portal:
            names = ", ".join(EVENT_LABELS[e].lower() for e in from_portal)
            watch_outs.append(
                WatchOut(
                    severity="info",
                    code="date_from_portal",
                    message=(
                        f"The documents do not state the {names}. It is taken from the portal "
                        "page, by day only. Check the portal for the time."
                    ),
                )
            )
        check_portal = any(w.code in {"date_conflict", "portal_date_differs"} for w in watch_outs)

        now = datetime.now(UTC)
        brief = TenderBrief(
            tender_id=tender.id,
            generated_at=now,
            model=self._llm.model,
            prompt_version=PROMPT_VERSION,
            input_signature=signature,
            documents=[self._brief_document(d) for d in [*core_docs, *corrigendum_docs]],
            facts=facts,
            corrigenda=corrigenda,
            timeline=timeline,
            watch_outs=watch_outs,
            five_line=render_five_line(tender, good_facts, timeline, check_portal=check_portal),
            one_page_markdown=render_one_page(tender, good_facts, timeline, watch_outs),
            search_text=build_search_text(tender, good_facts, good_corrigenda),
            facts_total=total,
            facts_verified=verified,
            usage=usage.as_dict(),
        )
        await self._briefs.save(brief)
        written = await self._tenders.apply_brief(
            tender.id,
            ai_fields={
                "summary": brief.five_line,
                "search_text": brief.search_text,
                "brief_generated_at": now,
                "brief_signature": signature,
                "bid_due_extensions": timeline.bid_due_extensions,
                "bid_due_extended_days": timeline.bid_due_extended_days,
                "processed_at": now,
            },
            amounts=amounts_for_write_back(good_facts),
        )
        logger.info(
            "Brief for %s: %d of %d facts verified, %d tokens in, amounts written: %s",
            tender.id,
            verified,
            total,
            usage.prompt_tokens,
            sorted(k for k in written if k != "amounts_source"),
        )
        return BriefResult(brief=brief, regenerated=True, amounts_written=written)

    @staticmethod
    def _complete_corrigenda(
        found: list[CorrigendumFact],
        readable: list[PreparedDocument],
        unreadable: list[PreparedDocument],
        *,
        failed: bool,
    ) -> list[CorrigendumFact]:
        """Make sure every corrigendum appears, marking the ones that could not be read."""
        by_doc = {item.doc_id: item for item in found}
        unreadable_ids = {document.record.id for document in unreadable}
        result: list[CorrigendumFact] = []
        for document in [*readable, *unreadable]:
            record = document.record
            item = by_doc.get(record.id)
            if item is None:
                if record.id in unreadable_ids:
                    note = "It has no readable text (scanned pages that could not be read)."
                elif failed:
                    note = "It was not read because the model call failed."
                else:
                    note = "The model returned nothing for this document."
                item = CorrigendumFact(
                    doc_id=record.id,
                    doc_label=record.label,
                    number=record.corrigendum_no,
                    unreadable=True,
                    note=note,
                )
            result.append(item)
        return result

    @staticmethod
    def _coverage(documents: list[PreparedDocument]) -> list[DocumentCoverage]:
        coverage: list[DocumentCoverage] = []
        for document in documents:
            record = document.record
            last_shown = max((n for n, _ in document.shown), default=0)
            is_corrigendum = record.kind == DocumentKind.CORRIGENDUM
            unread = (
                [p for p in record.unread_pages if p <= max(last_shown, 1)]
                if is_corrigendum
                else list(record.unread_pages)
            )
            coverage.append(
                DocumentCoverage(
                    label=record.label,
                    is_corrigendum=is_corrigendum,
                    page_count=record.page_count or len(document.all_pages),
                    unread_pages=len(unread),
                    ocr_pages=len(record.ocr_pages),
                    shown_pages=len(document.shown)
                    if document.cut and not is_corrigendum
                    else None,
                )
            )
        return coverage

    @staticmethod
    def _brief_document(document: PreparedDocument) -> BriefDocument:
        record = document.record
        shown_numbers = {n for n, _ in document.shown}
        return BriefDocument(
            token=document.token,
            doc_id=record.id,
            kind=record.kind,
            label=record.label,
            url=record.url,
            page_count=record.page_count,
            pages_read=len(document.shown),
            from_ocr=bool(shown_numbers & set(record.ocr_pages)),
            sha256=record.content_sha256,
        )
