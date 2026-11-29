"""In-memory fakes and builders shared by the offline tests (no database, network or model)."""

from __future__ import annotations

import hashlib
import re
from collections.abc import Callable, Iterable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pymupdf
from pydantic import BaseModel

from bid_setu.core.exceptions import DocumentDownloadError
from bid_setu.db.repositories.tenders import plan_amount_update
from bid_setu.domain.brief import TenderBrief
from bid_setu.domain.documents import (
    ChunkHit,
    DocumentStatus,
    IngestRun,
    PageText,
    TenderChunk,
    TenderDocumentRecord,
    make_document_id,
)
from bid_setu.domain.models import (
    DocumentKind,
    SourceId,
    Tender,
    TenderDocument,
    compute_content_hash,
    make_tender_id,
)
from bid_setu.llm.client import JsonResult, LlmUsage
from bid_setu.scraper.http import FetchedFile

NOW = datetime(2026, 10, 1, 6, 0, tzinfo=UTC)


# --------------------------------------------------------------------------- builders


def make_tender(
    *,
    portal_id: str = "2026_NHIDC_925785_1",
    title: str = "Construction of Uni-Directional Singhpora - Vailoo Twin Tube Tunnel on NH-244 "
    "in the Union Territory of Jammu and Kashmir on EPC mode",
    documents: Iterable[tuple[DocumentKind, str, str]] = (),
    closing_at: datetime | None = None,
    original_closing_at: datetime | None = None,
    has_corrigendum: bool = False,
) -> Tender:
    docs = [TenderDocument(kind=k, label=label, url=url) for k, label, url in documents]
    closing = closing_at or datetime(2026, 12, 10, 9, 30, tzinfo=UTC)
    payload = {"id": portal_id, "documents": [d.model_dump(mode="json") for d in docs]}
    return Tender(
        id=make_tender_id(SourceId.NHIDCL, portal_id),
        source=SourceId.NHIDCL,
        source_key=portal_id,
        portal_tender_id=portal_id,
        title=title,
        organization="NHIDCL",
        state="Union Territory of Jammu and Kashmir",
        category="road",
        is_road_related=True,
        closing_at=closing,
        original_closing_at=original_closing_at or closing,
        has_corrigendum=has_corrigendum,
        source_url=f"https://nhidcl.com/en/tender/{portal_id.lower()}",
        documents=docs,
        content_hash=compute_content_hash(payload),
        first_seen_at=NOW,
        last_seen_at=NOW,
        portal_updated_at=NOW,
    )


def make_text_pdf(pages: list[str]) -> bytes:
    """A PDF with one text page per string."""
    document = pymupdf.open()
    for text in pages:
        page = document.new_page()
        page.insert_textbox(pymupdf.Rect(40, 40, 555, 800), text, fontsize=10)
    data = document.tobytes()
    document.close()
    return data


def make_pdf(pages: list[tuple[str, bool]]) -> bytes:
    """A PDF where each page is text, or (when the flag is True) a picture of that text."""
    document = pymupdf.open()
    for text, scanned in pages:
        if not scanned:
            page = document.new_page()
            page.insert_textbox(pymupdf.Rect(40, 40, 555, 800), text, fontsize=10)
            continue
        scratch = pymupdf.open()
        source = scratch.new_page()
        source.insert_textbox(pymupdf.Rect(40, 40, 555, 800), text, fontsize=14)
        pixmap = source.get_pixmap(dpi=110)
        scratch.close()
        page = document.new_page()
        page.insert_image(page.rect, pixmap=pixmap)
    data = document.tobytes()
    document.close()
    return data


def make_record(
    tender: Tender,
    *,
    kind: DocumentKind,
    label: str,
    pages: list[str],
    order_index: int = 0,
    corrigendum_no: int | None = None,
    ocr_pages: Iterable[int] = (),
    unread_pages: Iterable[int] = (),
    url: str | None = None,
) -> tuple[TenderDocumentRecord, list[PageText]]:
    """A read document and its pages, as ingest would have stored them."""
    doc_url = url or f"https://nhidcl.com/files/{label.lower().replace(' ', '_')}.pdf"
    record = TenderDocumentRecord(
        id=make_document_id(tender.id, doc_url),
        tender_id=tender.id,
        source=tender.source,
        kind=kind,
        label=label,
        url=doc_url,
        order_index=order_index,
        corrigendum_no=corrigendum_no,
        status=DocumentStatus.CHUNKED,
        pipeline_version=1,
        content_sha256=hashlib.sha256(f"{label}|{'|'.join(pages)}".encode()).hexdigest(),
        page_count=len(pages),
        ocr_pages=sorted(ocr_pages),
        unread_pages=sorted(unread_pages),
        chunk_count=1,
    )
    page_rows = [
        PageText(
            doc_id=record.id,
            tender_id=tender.id,
            page_no=index,
            text=text,
            ocr=index in set(record.ocr_pages),
        )
        for index, text in enumerate(pages, start=1)
    ]
    return record, page_rows


# --------------------------------------------------------------------------- language model


class FakeLlm:
    """A model that returns scripted JSON, by label prefix, and records every call."""

    model = "fake-kimi"
    configured = True

    def __init__(self, scripts: dict[str, list[Any]] | None = None) -> None:
        self.scripts = {key: list(value) for key, value in (scripts or {}).items()}
        self.calls: list[dict[str, Any]] = []

    async def complete_json[T: BaseModel](
        self,
        *,
        system: str,
        user: str,
        schema: type[T],
        effort: str,
        max_output_tokens: int,
        label: str,
    ) -> JsonResult[T]:
        self.calls.append(
            {"label": label, "system": system, "user": user, "effort": effort, "schema": schema}
        )
        key = next((k for k in self.scripts if label.startswith(k)), None)
        if key is None or not self.scripts[key]:
            raise AssertionError(f"Unexpected model call: {label}")
        item = self.scripts[key].pop(0)
        if callable(item):
            item = item(system, user)
        if isinstance(item, BaseException):
            raise item
        return JsonResult(
            data=schema.model_validate(item),
            usage=LlmUsage(calls=1, prompt_tokens=max(1, len(user) // 4), completion_tokens=120),
        )

    def calls_for(self, prefix: str) -> list[dict[str, Any]]:
        return [call for call in self.calls if call["label"].startswith(prefix)]


# --------------------------------------------------------------------------- repositories


class InMemoryTenders:
    def __init__(self, tenders: Iterable[Tender] = ()) -> None:
        self.items: dict[str, Tender] = {t.id: t for t in tenders}

    async def get_by_id(self, ref: str) -> Tender | None:
        if ref in self.items:
            return self.items[ref]
        return next((t for t in self.items.values() if t.portal_tender_id == ref), None)

    async def apply_brief(
        self,
        tender_id: str,
        *,
        ai_fields: dict[str, Any],
        amounts: dict[str, int | None],
    ) -> dict[str, Any]:
        tender = self.items[tender_id]
        view = {
            "estimated_value_inr": tender.estimated_value_inr,
            "emd_inr": tender.emd_inr,
            "document_fee_inr": tender.document_fee_inr,
            "amounts_source": tender.amounts_source,
        }
        updates = plan_amount_update(view, amounts)
        ai = tender.ai.model_copy(update=ai_fields)
        self.items[tender_id] = tender.model_copy(update={"ai": ai, **updates})
        return updates

    async def list_ids_for_ingest(self, *, limit: int | None = None, **_: Any) -> list[str]:
        ordered = sorted(self.items.values(), key=lambda t: t.closing_at or NOW)
        ids = [t.id for t in ordered]
        return ids[:limit] if limit else ids


class InMemoryDocuments:
    def __init__(self) -> None:
        self.items: dict[str, TenderDocumentRecord] = {}

    async def list_for_tender(self, tender_id: str) -> list[TenderDocumentRecord]:
        rows = [r for r in self.items.values() if r.tender_id == tender_id]
        return [r.model_copy(deep=True) for r in sorted(rows, key=lambda r: r.order_index)]

    async def get(self, doc_id: str) -> TenderDocumentRecord | None:
        record = self.items.get(doc_id)
        return record.model_copy(deep=True) if record else None

    async def save(self, record: TenderDocumentRecord) -> None:
        self.items[record.id] = record.model_copy(deep=True)

    async def delete_many(self, doc_ids: Iterable[str]) -> int:
        removed = 0
        for doc_id in list(doc_ids):
            removed += 1 if self.items.pop(doc_id, None) else 0
        return removed

    async def delete_for_tender(self, tender_id: str) -> int:
        ids = [r.id for r in self.items.values() if r.tender_id == tender_id]
        return await self.delete_many(ids)


class InMemoryPages:
    def __init__(self) -> None:
        self.items: dict[tuple[str, int], PageText] = {}

    async def replace_for_document(
        self, doc_id: str, tender_id: str, pages: list[PageText]
    ) -> None:
        for key in [k for k in self.items if k[0] == doc_id]:
            del self.items[key]
        for page in pages:
            self.items[(doc_id, page.page_no)] = page

    async def get_document_pages(self, doc_id: str) -> dict[int, PageText]:
        return {n: p for (d, n), p in sorted(self.items.items()) if d == doc_id}

    async def get_pages(self, doc_id: str, numbers: Iterable[int]) -> dict[int, PageText]:
        wanted = set(numbers)
        return {n: p for (d, n), p in self.items.items() if d == doc_id and n in wanted}

    async def delete_for_documents(self, doc_ids: Iterable[str]) -> int:
        ids = set(doc_ids)
        keys = [k for k in self.items if k[0] in ids]
        for key in keys:
            del self.items[key]
        return len(keys)

    def add(self, pages: Iterable[PageText]) -> None:
        for page in pages:
            self.items[(page.doc_id, page.page_no)] = page


def _hit(chunk: TenderChunk, score: float = 0.0) -> ChunkHit:
    return ChunkHit(
        id=chunk.id,
        tender_id=chunk.tender_id,
        doc_id=chunk.doc_id,
        doc_kind=chunk.doc_kind,
        doc_label=chunk.doc_label,
        corrigendum_no=chunk.corrigendum_no,
        doc_order=chunk.doc_order,
        chunk_index=chunk.chunk_index,
        page_start=chunk.page_start,
        page_end=chunk.page_end,
        heading=chunk.heading,
        text=chunk.text,
        from_ocr=chunk.from_ocr,
        score=score,
    )


def _tokens(text: str) -> set[str]:
    return set(re.findall(r"[a-z0-9]+", text.lower()))


class InMemoryChunks:
    """Chunks with a crude keyword ranking standing in for both search legs."""

    def __init__(self) -> None:
        self.items: dict[str, TenderChunk] = {}
        self.vector_error: Exception | None = None
        self.text_error: Exception | None = None
        self.vector_queries: list[str] = []

    async def replace_for_document(self, doc_id: str, chunks: list[TenderChunk]) -> None:
        for chunk_id in [i for i, c in self.items.items() if c.doc_id == doc_id]:
            del self.items[chunk_id]
        for chunk in chunks:
            self.items[chunk.id] = chunk

    async def delete_for_documents(self, doc_ids: Iterable[str]) -> int:
        ids = set(doc_ids)
        keys = [i for i, c in self.items.items() if c.doc_id in ids]
        for key in keys:
            del self.items[key]
        return len(keys)

    async def count_for_tender(self, tender_id: str) -> int:
        return sum(1 for c in self.items.values() if c.tender_id == tender_id)

    def _ranked(self, query: str, tender_ids: list[str] | None, limit: int) -> list[ChunkHit]:
        wanted = _tokens(query)
        rows: list[tuple[int, TenderChunk]] = []
        for chunk in self.items.values():
            if tender_ids and chunk.tender_id not in tender_ids:
                continue
            overlap = len(wanted & _tokens(chunk.text))
            if overlap:
                rows.append((overlap, chunk))
        rows.sort(key=lambda row: (-row[0], row[1].doc_order, row[1].chunk_index))
        return [_hit(chunk, float(score)) for score, chunk in rows[:limit]]

    async def text_search(
        self, query: str, tender_ids: list[str] | None, limit: int
    ) -> list[ChunkHit]:
        if self.text_error is not None:
            raise self.text_error
        return self._ranked(query, tender_ids, limit)

    async def vector_search(
        self, query: str, tender_ids: list[str] | None, limit: int, num_candidates: int
    ) -> list[ChunkHit]:
        self.vector_queries.append(query)
        if self.vector_error is not None:
            raise self.vector_error
        return self._ranked(query, tender_ids, limit)

    async def first_chunks(self, doc_ids: list[str], per_document: int = 1) -> list[ChunkHit]:
        rows = [
            c for c in self.items.values() if c.doc_id in doc_ids and c.chunk_index < per_document
        ]
        rows.sort(key=lambda c: (c.doc_order, c.chunk_index))
        return [_hit(c) for c in rows]

    async def get_many(self, chunk_ids: list[str]) -> list[ChunkHit]:
        return [_hit(self.items[i]) for i in chunk_ids if i in self.items]


class InMemoryBriefs:
    def __init__(self) -> None:
        self.items: dict[str, TenderBrief] = {}

    async def get(self, tender_id: str) -> TenderBrief | None:
        brief = self.items.get(tender_id)
        return brief.model_copy(deep=True) if brief else None

    async def save(self, brief: TenderBrief) -> None:
        self.items[brief.tender_id] = brief.model_copy(deep=True)

    async def delete(self, tender_id: str) -> bool:
        return self.items.pop(tender_id, None) is not None


class InMemoryIngestRuns:
    def __init__(self) -> None:
        self.items: dict[str, IngestRun] = {}

    async def create(self, run: IngestRun) -> None:
        self.items[run.run_id] = run.model_copy(deep=True)

    async def update(self, run: IngestRun) -> None:
        self.items[run.run_id] = run.model_copy(deep=True)

    async def get(self, run_id: str) -> IngestRun | None:
        run = self.items.get(run_id)
        return run.model_copy(deep=True) if run else None

    async def list_recent(self, *, limit: int = 20) -> list[IngestRun]:
        rows = sorted(self.items.values(), key=lambda r: r.started_at, reverse=True)
        return [r.model_copy(deep=True) for r in rows[:limit]]


# --------------------------------------------------------------------------- download and OCR


class FakeHttp:
    """Stands in for PoliteHttpClient: serves prepared PDF bytes and records the downloads."""

    def __init__(
        self,
        files: dict[str, bytes],
        errors: dict[str, Exception] | None = None,
    ) -> None:
        self.files = files
        self.errors = errors or {}
        self.downloads: list[str] = []

    async def __aenter__(self) -> FakeHttp:
        return self

    async def __aexit__(self, *_: object) -> None:
        return None

    async def download_file(
        self,
        url: str,
        dest: Path,
        *,
        timeout_seconds: float,
        max_bytes: int,
    ) -> FetchedFile:
        self.downloads.append(url)
        if url in self.errors:
            raise self.errors[url]
        if url not in self.files:
            raise DocumentDownloadError(f"HTTP 404 for {url}")
        data = self.files[url]
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(data)
        return FetchedFile(
            url=url,
            path=dest,
            size_bytes=len(data),
            content_sha256=hashlib.sha256(data).hexdigest(),
            content_type="application/pdf",
        )


class FakeOcr:
    """Returns scripted text for each page image, in call order."""

    def __init__(self, texts: list[str] | Callable[[int], str] | None = None) -> None:
        self.available = True
        self.calls = 0
        self._texts = texts

    async def recognize(self, png: bytes) -> str:
        assert png.startswith(b"\x89PNG")
        index = self.calls
        self.calls += 1
        if callable(self._texts):
            return self._texts(index)
        if self._texts:
            return self._texts[min(index, len(self._texts) - 1)]
        return "Scanned page text read by OCR with enough letters and digits to count 12345"


def days_after(base: datetime, days: int) -> datetime:
    return base + timedelta(days=days)
