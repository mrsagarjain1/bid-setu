"""Reads the documents of tenders: download, read the pages (OCR for scans), clean, chunk, store.

Everything that waits (downloads, OCR processes, database calls) is asyncio. PDF parsing runs on a
worker thread, so the event loop stays free. A run handles several tenders at once, each tender's
documents at once, and a failing document never stops the others.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import logging
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

from bid_setu.brief.service import BriefService
from bid_setu.core.config import Settings
from bid_setu.core.exceptions import (
    AppError,
    ConflictError,
    NotFoundError,
    ScraperBlockedError,
    ValidationAppError,
)
from bid_setu.db.repositories import (
    ChunkRepository,
    DocumentRepository,
    IngestRunRepository,
    PageRepository,
    TenderRepository,
)
from bid_setu.domain.documents import (
    PIPELINE_VERSION,
    SKIPPED_KINDS,
    DocumentStatus,
    IngestRun,
    IngestRunStatus,
    PageText,
    TenderChunk,
    TenderDocumentRecord,
    display_labels,
    document_file_path,
    infer_document_kind,
    make_document_id,
    parse_corrigendum_number,
)
from bid_setu.domain.models import DocumentKind, Tender
from bid_setu.ingest.chunker import PageInput, chunk_pages
from bid_setu.ingest.cleaning import clean_page_text, strip_repeated_lines
from bid_setu.ingest.ocr import OcrError, TesseractOcr
from bid_setu.ingest.pdf import PdfFile, PdfPage, PdfReadError
from bid_setu.scraper.http import PoliteHttpClient

logger = logging.getLogger(__name__)

MAX_ATTEMPTS = 4
"""A document that failed this many times is left alone until a run with force."""

MAX_RUN_ERRORS = 50

MIN_OCR_ALNUM = 20
"""OCR text with fewer letters and digits than this is treated as an empty page."""


# --------------------------------------------------------------------------- pure helpers


def build_document_records(
    tender: Tender, *, now: datetime | None = None
) -> list[TenderDocumentRecord]:
    """The records for the documents on a tender's portal page, in listing order."""
    stamp = now or datetime.now(UTC)
    kinds = [infer_document_kind(d.kind, d.label, d.url) for d in tender.documents]
    labels = display_labels(
        [(kind, d.label, d.url) for kind, d in zip(kinds, tender.documents, strict=True)]
    )
    records: dict[str, TenderDocumentRecord] = {}
    for index, (doc, kind, label) in enumerate(zip(tender.documents, kinds, labels, strict=True)):
        doc_id = make_document_id(tender.id, doc.url)
        if doc_id in records:
            continue
        records[doc_id] = TenderDocumentRecord(
            id=doc_id,
            tender_id=tender.id,
            source=tender.source,
            kind=kind,
            label=label,
            url=doc.url,
            order_index=index,
            corrigendum_no=(
                parse_corrigendum_number(doc.label, doc.url)
                if kind == DocumentKind.CORRIGENDUM
                else None
            ),
            status=DocumentStatus.SKIPPED if kind in SKIPPED_KINDS else DocumentStatus.PENDING,
            first_seen_at=stamp,
            updated_at=stamp,
        )
    return list(records.values())


@dataclass
class ListingPlan:
    """What to do with the stored documents of a tender after reading its portal listing."""

    records: list[TenderDocumentRecord]
    removed: list[TenderDocumentRecord] = field(default_factory=list)
    purge: list[TenderDocumentRecord] = field(default_factory=list)
    """Documents that stay listed but must lose their stored pages and chunks."""


def plan_listing_sync(
    existing: dict[str, TenderDocumentRecord],
    wanted: list[TenderDocumentRecord],
    *,
    now: datetime | None = None,
) -> ListingPlan:
    """Merge the stored records with the documents now listed on the portal.

    A document that was read keeps its state. A document no longer listed is removed, but only
    when the listing is not empty (a failed portal fetch must not wipe a tender's documents).
    """
    stamp = now or datetime.now(UTC)
    plan = ListingPlan(records=[])
    for new in wanted:
        old = existing.get(new.id)
        if old is None:
            plan.records.append(new)
            continue
        status = old.status
        if new.kind in SKIPPED_KINDS:
            if old.status != DocumentStatus.SKIPPED:
                plan.purge.append(old)
            status = DocumentStatus.SKIPPED
        elif old.status == DocumentStatus.SKIPPED:
            status = DocumentStatus.PENDING
        changes = {
            "kind": new.kind,
            "label": new.label,
            "order_index": new.order_index,
            "corrigendum_no": new.corrigendum_no,
            "status": status,
        }
        if any(getattr(old, name) != value for name, value in changes.items()):
            plan.records.append(old.model_copy(update={**changes, "updated_at": stamp}))
        else:
            plan.records.append(old)
    if wanted:
        listed = {record.id for record in wanted}
        plan.removed = [record for doc_id, record in existing.items() if doc_id not in listed]
    return plan


def needs_work(record: TenderDocumentRecord, *, force: bool) -> bool:
    """True when the document still has to be downloaded, read or chunked."""
    if record.status == DocumentStatus.SKIPPED:
        return False
    if force:
        return True
    if record.status == DocumentStatus.CHUNKED and record.pipeline_version == PIPELINE_VERSION:
        return False
    return not (record.status == DocumentStatus.FAILED and record.attempts >= MAX_ATTEMPTS)


def build_embed_text(
    *,
    tender_title: str,
    portal_tender_id: str | None,
    doc_label: str,
    kind: DocumentKind,
    heading: str | None,
    page_start: int,
    page_end: int,
    text: str,
) -> str:
    """The text that is embedded: where the passage comes from, then the passage."""
    title = " ".join(tender_title.split())
    if len(title) > 140:
        title = title[:137].rstrip() + "..."
    ident = f" ({portal_tender_id})" if portal_tender_id else ""
    pages = str(page_start) if page_start == page_end else f"{page_start}-{page_end}"
    header = [f"Tender: {title}{ident}", f"Document: {doc_label} [{kind.value}]"]
    if heading:
        header.append(f"Section: {heading}")
    header.append(f"Pages: {pages}")
    return "\n".join(header) + "\n\n" + text


def build_chunks(
    tender: Tender,
    record: TenderDocumentRecord,
    pages: list[PageText],
    *,
    max_words: int,
    overlap_words: int,
    batch_id: str,
) -> list[TenderChunk]:
    drafts = chunk_pages(
        [PageInput(page_no=p.page_no, text=p.text, ocr=p.ocr) for p in pages],
        max_words=max_words,
        overlap_words=overlap_words,
    )
    chunks: list[TenderChunk] = []
    for draft in drafts:
        digest = hashlib.sha256(f"{record.id}|{batch_id}|{draft.index}".encode()).hexdigest()[:16]
        chunks.append(
            TenderChunk(
                id=f"chk_{digest}",
                tender_id=tender.id,
                doc_id=record.id,
                doc_kind=record.kind,
                doc_label=record.label,
                corrigendum_no=record.corrigendum_no,
                doc_order=record.order_index,
                chunk_index=draft.index,
                page_start=draft.page_start,
                page_end=draft.page_end,
                heading=draft.heading,
                text=draft.text,
                embed_text=build_embed_text(
                    tender_title=tender.title,
                    portal_tender_id=tender.portal_tender_id,
                    doc_label=record.label,
                    kind=record.kind,
                    heading=draft.heading,
                    page_start=draft.page_start,
                    page_end=draft.page_end,
                    text=draft.text,
                ),
                word_count=draft.word_count,
                from_ocr=draft.from_ocr,
                batch_id=batch_id,
            )
        )
    return chunks


# --------------------------------------------------------------------------- the service


@dataclass
class _RunContext:
    run: IngestRun
    http: PoliteHttpClient
    force: bool
    make_briefs: bool
    downloads: asyncio.Semaphore
    ocr_pages: asyncio.Semaphore
    blocked: ScraperBlockedError | None = None


class IngestService:
    """Reads tender documents into the database and keeps them up to date."""

    def __init__(
        self,
        *,
        settings: Settings,
        tenders: TenderRepository,
        documents: DocumentRepository,
        pages: PageRepository,
        chunks: ChunkRepository,
        runs: IngestRunRepository,
        ocr: TesseractOcr,
        brief_service: BriefService | None = None,
        http_factory: Callable[[Settings], PoliteHttpClient] = PoliteHttpClient,
    ) -> None:
        self._settings = settings
        self._tenders = tenders
        self._documents = documents
        self._pages = pages
        self._chunks = chunks
        self._runs = runs
        self._ocr = ocr
        self._briefs = brief_service
        self._http_factory = http_factory
        self._active = False
        self._background: set[asyncio.Task[IngestRun]] = set()

    # ---- public entry points

    @property
    def busy(self) -> bool:
        return self._active

    def document_path(self, tender_id: str, doc_id: str) -> Path:
        return document_file_path(self._settings.data_dir, tender_id, doc_id)

    async def start(
        self,
        tender_ids: list[str],
        *,
        force: bool = False,
        make_briefs: bool = True,
    ) -> IngestRun:
        """Start a run in the background and return its record at once."""
        run = self._new_run(tender_ids, force=force, make_briefs=make_briefs)
        self._claim()
        try:
            await self._runs.create(run)
        except BaseException:
            self._active = False
            raise
        task = asyncio.create_task(self._execute(run), name=f"ingest-{run.run_id}")
        self._background.add(task)
        task.add_done_callback(self._background.discard)
        return run

    async def run(
        self,
        tender_ids: list[str],
        *,
        force: bool = False,
        make_briefs: bool = True,
    ) -> IngestRun:
        """Run to the end and return the finished run record."""
        run = self._new_run(tender_ids, force=force, make_briefs=make_briefs)
        self._claim()
        try:
            await self._runs.create(run)
        except BaseException:
            self._active = False
            raise
        return await self._execute(run)

    def _claim(self) -> None:
        """Take the single run slot. Set before any await, so two callers cannot both get it."""
        if self._active:
            raise ConflictError("A document ingest run is already in progress.")
        self._active = True

    async def shutdown(self) -> None:
        """Stop background runs (used when the API stops)."""
        for task in list(self._background):
            task.cancel()
        if self._background:
            await asyncio.gather(*self._background, return_exceptions=True)

    # ---- one run

    @staticmethod
    def _new_run(tender_ids: list[str], *, force: bool, make_briefs: bool) -> IngestRun:
        unique = list(dict.fromkeys(tender_ids))
        return IngestRun(
            run_id=f"ing_{uuid.uuid4().hex[:12]}",
            force=force,
            make_briefs=make_briefs,
            tender_ids=unique,
            tenders_total=len(unique),
        )

    async def _execute(self, run: IngestRun) -> IngestRun:
        try:
            try:
                async with self._http_factory(self._settings) as http:
                    context = _RunContext(
                        run=run,
                        http=http,
                        force=run.force,
                        make_briefs=run.make_briefs,
                        downloads=asyncio.Semaphore(self._settings.ingest_download_concurrency),
                        ocr_pages=asyncio.Semaphore(self._settings.ocr_concurrency * 2),
                    )
                    tender_slots = asyncio.Semaphore(self._settings.ingest_tender_concurrency)

                    async def one(tender_id: str) -> None:
                        async with tender_slots:
                            await self._ingest_tender(tender_id, context)

                    async with asyncio.TaskGroup() as group:
                        for tender_id in run.tender_ids:
                            group.create_task(one(tender_id))
                if context.blocked is not None:
                    run.status = IngestRunStatus.PARTIAL
                    run.error_message = f"Stopped early: {context.blocked.message}"
                elif run.documents_failed or run.briefs_failed or run.errors:
                    run.status = IngestRunStatus.PARTIAL
                else:
                    run.status = IngestRunStatus.COMPLETED
            except asyncio.CancelledError:
                run.status = IngestRunStatus.FAILED
                run.error_message = "The run was interrupted."
                raise
            except Exception as exc:
                logger.exception("Ingest run %s failed", run.run_id)
                run.status = IngestRunStatus.FAILED
                run.error_message = f"{type(exc).__name__}: {exc}"[:500]
            finally:
                run.finished_at = datetime.now(UTC)
                with contextlib.suppress(Exception):
                    await asyncio.shield(self._runs.update(run))
        finally:
            self._active = False
        logger.info(
            "Ingest %s %s: tenders=%d new=%d updated=%d unchanged=%d failed=%d chunks=%d ocr=%d "
            "briefs=%d",
            run.run_id,
            run.status.value,
            run.tenders_done,
            run.documents_new,
            run.documents_updated,
            run.documents_unchanged,
            run.documents_failed,
            run.chunks_written,
            run.ocr_pages,
            run.briefs_generated,
        )
        return run

    @staticmethod
    def _note_error(run: IngestRun, message: str) -> None:
        if len(run.errors) < MAX_RUN_ERRORS:
            run.errors.append(message[:300])

    # ---- one tender

    async def _ingest_tender(self, tender_id: str, ctx: _RunContext) -> None:
        run = ctx.run
        try:
            tender = await self._tenders.get_by_id(tender_id)
            if tender is None:
                self._note_error(run, f"{tender_id}: tender not found")
                return
            records = await self._sync_listing(tender)
            todo = [r for r in records if needs_work(r, force=ctx.force)]
            run.documents_unchanged += len(records) - len(todo)
            # each document handles its own failure and records it, so nothing is raised here
            await asyncio.gather(*(self._process_document(tender, record, ctx) for record in todo))
            if ctx.make_briefs and self._briefs is not None and self._briefs.llm_configured:
                await self._make_brief(tender, ctx)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.exception("Ingest of %s failed", tender_id)
            self._note_error(run, f"{tender_id}: {type(exc).__name__}: {exc}")
        finally:
            run.tenders_done += 1
            with contextlib.suppress(Exception):
                await asyncio.shield(self._runs.update(run))

    async def _sync_listing(self, tender: Tender) -> list[TenderDocumentRecord]:
        existing = {r.id: r for r in await self._documents.list_for_tender(tender.id)}
        plan = plan_listing_sync(existing, build_document_records(tender))
        gone = [*plan.removed, *plan.purge]
        if gone:
            ids = [r.id for r in gone]
            await self._chunks.delete_for_documents(ids)
            await self._pages.delete_for_documents(ids)
            for record in plan.removed:
                self._delete_file(self.document_path(tender.id, record.id))
        if plan.removed:
            await self._documents.delete_many(r.id for r in plan.removed)
        for record in plan.records:
            if record.id not in existing or existing[record.id] != record:
                await self._documents.save(record)
        return plan.records

    @staticmethod
    def _delete_file(path: Path) -> None:
        with contextlib.suppress(OSError):
            path.unlink(missing_ok=True)

    async def _make_brief(self, tender: Tender, ctx: _RunContext) -> None:
        assert self._briefs is not None
        try:
            result = await self._briefs.generate(tender.id, force=ctx.force)
        except ValidationAppError as exc:
            logger.info("No brief for %s: %s", tender.id, exc.message)
            return
        except AppError as exc:
            ctx.run.briefs_failed += 1
            self._note_error(ctx.run, f"{tender.id}: brief: {exc.message}")
            return
        if result.regenerated:
            ctx.run.briefs_generated += 1

    # ---- one document

    async def _process_document(
        self,
        tender: Tender,
        record: TenderDocumentRecord,
        ctx: _RunContext,
    ) -> None:
        run = ctx.run
        was_read = record.status == DocumentStatus.CHUNKED
        path = self.document_path(tender.id, record.id)
        record = record.model_copy(
            update={"attempts": record.attempts + 1, "error": None, "updated_at": datetime.now(UTC)}
        )
        try:
            if ctx.blocked is not None:
                raise ScraperBlockedError(
                    ctx.blocked.message, block_kind=ctx.blocked.block_kind, url=ctx.blocked.url
                )
            await self._fetch(record, path, ctx)
            record = await self._read_and_store(tender, record, path, ctx)
        except ScraperBlockedError as exc:
            ctx.blocked = ctx.blocked or exc
            record = record.model_copy(
                update={"status": DocumentStatus.FAILED, "error": exc.message}
            )
            run.documents_failed += 1
            self._note_error(run, f"{tender.id}: {record.label}: {exc.message}")
        except Exception as exc:
            logger.warning("Document %s of %s failed: %s", record.label, tender.id, exc)
            if isinstance(exc, PdfReadError):
                self._delete_file(path)  # the file is bad: fetch it again next time
            record = record.model_copy(
                update={
                    "status": DocumentStatus.FAILED,
                    "error": f"{type(exc).__name__}: {exc}"[:500],
                }
            )
            run.documents_failed += 1
            self._note_error(run, f"{tender.id}: {record.label}: {exc}")
        else:
            if was_read:
                run.documents_updated += 1
            else:
                run.documents_new += 1
        await self._documents.save(record)

    async def _fetch(self, record: TenderDocumentRecord, path: Path, ctx: _RunContext) -> None:
        if not ctx.force and record.content_sha256 and await asyncio.to_thread(path.exists):
            return
        limit = self._settings.ingest_max_document_mb * 1024 * 1024
        async with ctx.downloads:
            fetched = await ctx.http.download_file(
                record.url,
                path,
                timeout_seconds=self._settings.ingest_document_timeout_seconds,
                max_bytes=limit,
            )
        record.size_bytes = fetched.size_bytes
        record.content_sha256 = fetched.content_sha256
        record.downloaded_at = datetime.now(UTC)
        record.local_path = str(path)

    async def _read_and_store(
        self,
        tender: Tender,
        record: TenderDocumentRecord,
        path: Path,
        ctx: _RunContext,
    ) -> TenderDocumentRecord:
        pdf = await PdfFile.open(path)
        try:
            read = await pdf.read_pages()
            ocr_text, unread = await self._ocr_scanned(pdf, read, ctx)
        finally:
            await pdf.close()

        raw_texts = [ocr_text.get(page.page_no, page.text) for page in read]
        cleaned = strip_repeated_lines(raw_texts)
        pages = [
            PageText(
                doc_id=record.id,
                tender_id=tender.id,
                page_no=page.page_no,
                text=text,
                ocr=page.page_no in ocr_text,
            )
            for page, text in zip(read, cleaned, strict=True)
        ]
        batch_id = uuid.uuid4().hex[:12]
        chunks = build_chunks(
            tender,
            record,
            pages,
            max_words=self._settings.chunk_max_words,
            overlap_words=self._settings.chunk_overlap_words,
            batch_id=batch_id,
        )
        await self._pages.replace_for_document(record.id, tender.id, pages)
        await self._chunks.replace_for_document(record.id, chunks)

        ctx.run.chunks_written += len(chunks)
        ctx.run.ocr_pages += len(ocr_text)
        logger.info(
            "Read %s of %s: %d pages, %d chunks, %d read by OCR, %d unread",
            record.label,
            tender.portal_tender_id or tender.id,
            pdf.page_count,
            len(chunks),
            len(ocr_text),
            len(unread),
        )
        return record.model_copy(
            update={
                "status": DocumentStatus.CHUNKED,
                "error": None,
                "attempts": 0,
                "pipeline_version": PIPELINE_VERSION,
                "page_count": pdf.page_count,
                "ocr_pages": sorted(ocr_text),
                "unread_pages": unread,
                "chunk_count": len(chunks),
                "local_path": str(path),
                "processed_at": datetime.now(UTC),
                "updated_at": datetime.now(UTC),
            }
        )

    async def _ocr_scanned(
        self,
        pdf: PdfFile,
        read: list[PdfPage],
        ctx: _RunContext,
    ) -> tuple[dict[int, str], list[int]]:
        """OCR the scanned pages. Returns (text by page, pages that stay unread)."""
        scanned = [page.page_no for page in read if page.needs_ocr]
        if not scanned:
            return {}, []
        if not (self._settings.ocr_enabled and self._ocr.available):
            return {}, scanned
        cap = self._settings.ocr_max_pages_per_document
        wanted, beyond = scanned[:cap], scanned[cap:]
        texts: dict[int, str] = {}
        unread = list(beyond)

        async def one(page_no: int) -> None:
            async with ctx.ocr_pages:
                try:
                    png = await pdf.render_png(page_no, self._settings.ocr_dpi)
                    text = clean_page_text(await self._ocr.recognize(png))
                except (OcrError, PdfReadError) as exc:
                    logger.warning("OCR failed on page %d of %s: %s", page_no, pdf.path.name, exc)
                    unread.append(page_no)
                    return
            if sum(1 for ch in text if ch.isalnum()) >= MIN_OCR_ALNUM:
                texts[page_no] = text
            else:
                texts[page_no] = ""

        async with asyncio.TaskGroup() as group:
            for page_no in wanted:
                group.create_task(one(page_no))
        return texts, sorted(unread)


# --------------------------------------------------------------------------- selecting tenders


async def pick_tender_ids(
    tenders: TenderRepository,
    *,
    tender_refs: list[str] | None,
    limit: int | None,
    status: str = "active",
) -> list[str]:
    """Resolve tender ids or portal ids given by the user, or choose the next active road tenders."""
    if tender_refs:
        ids: list[str] = []
        for ref in tender_refs:
            tender = await tenders.get_by_id(ref)
            if tender is None:
                raise NotFoundError(f"Tender not found: {ref}")
            ids.append(tender.id)
        return list(dict.fromkeys(ids))
    return await tenders.list_ids_for_ingest(
        status="all" if status == "all" else "active", limit=limit
    )
