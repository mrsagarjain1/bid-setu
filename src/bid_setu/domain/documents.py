"""Models for the tender documents that bid-setu downloads, reads and indexes."""

from __future__ import annotations

import hashlib
import re
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path

from pydantic import BaseModel, Field

from bid_setu.domain.models import DocumentKind, SourceId

PIPELINE_VERSION = 1
"""Bump when text cleaning or chunking changes, so documents already read are read again."""

SKIPPED_KINDS: frozenset[DocumentKind] = frozenset({DocumentKind.DRAWINGS})
"""Drawings are huge image files with no useful text, so they are listed but never read."""


def utcnow() -> datetime:
    return datetime.now(UTC)


class DocumentStatus(StrEnum):
    PENDING = "pending"
    DOWNLOADED = "downloaded"
    EXTRACTED = "extracted"
    CHUNKED = "chunked"
    FAILED = "failed"
    SKIPPED = "skipped"


def make_document_id(tender_id: str, url: str) -> str:
    """Deterministic id for one document of one tender (stable across scrapes)."""
    digest = hashlib.sha256(f"{tender_id}|{url}".encode()).hexdigest()[:16]
    return f"doc_{digest}"


def document_file_path(data_dir: Path, tender_id: str, doc_id: str) -> Path:
    """Where the downloaded PDF of one document is kept. The file may not exist (yet).

    Only ids that bid-setu made itself (`tnd_...`, `doc_...`) are ever put in this path.
    """
    return (data_dir / "documents" / tender_id / f"{doc_id}.pdf").resolve()


_ROMAN = {
    "i": 1,
    "ii": 2,
    "iii": 3,
    "iv": 4,
    "v": 5,
    "vi": 6,
    "vii": 7,
    "viii": 8,
    "ix": 9,
    "x": 10,
}
_CORRIGENDUM_NO = re.compile(
    r"corrigendum[\s_\-]*(?:no\.?)?[\s_\-]*([ivx]{1,5}|\d{1,3})(?![A-Za-z0-9])",
    re.IGNORECASE,
)


def parse_corrigendum_number(label: str, url: str = "") -> int | None:
    """Read the corrigendum number from labels such as 'Corrigendum No. 2' or 'Corrigendum-III'."""
    filename = file_name_of(url)
    for text in (label, filename):
        match = _CORRIGENDUM_NO.search(text)
        if match is None:
            continue
        token = match.group(1).lower()
        if token.isdigit():
            return int(token)
        if token in _ROMAN:
            return _ROMAN[token]
    return None


def file_name_of(url: str) -> str:
    """Last path segment of a document URL, without query string."""
    return url.split("?", 1)[0].split("#", 1)[0].rstrip("/").rsplit("/", 1)[-1]


def infer_document_kind(portal_kind: DocumentKind, label: str, url: str) -> DocumentKind:
    """Fix the kind when the portal files a DCA, schedules or drawings file under 'RFP'.

    Some NHIDCL tenders list four files that are all labelled 'RFP' while the file names say
    rfp_36.pdf, dca_0.pdf, schedules_0.pdf and tcs_drawings_0.pdf. A kind that the portal set to
    something specific (NIT, DCA, corrigendum and so on) is never changed.
    """
    if portal_kind not in (DocumentKind.RFP, DocumentKind.OTHER):
        return portal_kind
    stem = file_name_of(url).lower().rsplit(".", 1)[0]
    if "drawing" in stem and not stem.startswith(("rfp", "nit")):
        return DocumentKind.DRAWINGS
    if re.match(r"^dca([^a-z]|$)", stem):
        return DocumentKind.DCA
    if re.match(r"^schedules?([^a-z]|$)", stem):
        return DocumentKind.SCHEDULES
    if portal_kind is DocumentKind.OTHER:
        if "corrigendum" in stem or stem.startswith("corri"):
            return DocumentKind.CORRIGENDUM
        if "boq" in stem:
            return DocumentKind.BOQ
        if re.match(r"^nit([^a-z]|$)", stem):
            return DocumentKind.NIT
    return portal_kind


def display_labels(items: list[tuple[DocumentKind, str, str]]) -> list[str]:
    """Labels for the documents of one tender; a file name is added only where labels repeat.

    `items` holds (kind, portal label, url) in listing order. Two files that the portal both calls
    'RFP' become 'RFP (rfp_36_29.pdf)' and 'RFP (dca_0.pdf)'; a lone 'NIT' stays 'NIT'.
    """
    bases = [" ".join((label or "").split()) or kind.value.upper() for kind, label, _ in items]
    counts: dict[str, int] = {}
    for base in bases:
        counts[base.casefold()] = counts.get(base.casefold(), 0) + 1
    labels: list[str] = []
    for base, (_, _, url) in zip(bases, items, strict=True):
        if counts[base.casefold()] > 1:
            labels.append(f"{base} ({file_name_of(url)})")
        else:
            labels.append(base)
    return labels


class TenderDocumentRecord(BaseModel):
    """One file listed on a tender, with its download and reading state."""

    id: str
    tender_id: str
    source: SourceId
    kind: DocumentKind
    label: str
    url: str
    order_index: int = 0
    corrigendum_no: int | None = None

    status: DocumentStatus = DocumentStatus.PENDING
    error: str | None = None
    attempts: int = 0
    pipeline_version: int = 0

    content_sha256: str | None = None
    size_bytes: int | None = None
    page_count: int | None = None
    ocr_pages: list[int] = Field(default_factory=list)
    unread_pages: list[int] = Field(default_factory=list)
    chunk_count: int = 0
    local_path: str | None = None

    first_seen_at: datetime = Field(default_factory=utcnow)
    updated_at: datetime = Field(default_factory=utcnow)
    downloaded_at: datetime | None = None
    processed_at: datetime | None = None


class PageText(BaseModel):
    """Cleaned text of one PDF page (page numbers start at 1, as in a PDF viewer)."""

    doc_id: str
    tender_id: str
    page_no: int
    text: str
    ocr: bool = False


class TenderChunk(BaseModel):
    """A passage of one document, the unit that is embedded and retrieved."""

    id: str
    tender_id: str
    doc_id: str
    doc_kind: DocumentKind
    doc_label: str
    corrigendum_no: int | None = None
    doc_order: int = 0
    chunk_index: int
    page_start: int
    page_end: int
    heading: str | None = None
    text: str
    embed_text: str
    word_count: int
    from_ocr: bool = False
    batch_id: str
    created_at: datetime = Field(default_factory=utcnow)


class ChunkHit(BaseModel):
    """A chunk returned by a search, without its embedding text, with the search score."""

    id: str
    tender_id: str
    doc_id: str
    doc_kind: DocumentKind
    doc_label: str
    corrigendum_no: int | None = None
    doc_order: int = 0
    chunk_index: int
    page_start: int
    page_end: int
    heading: str | None = None
    text: str
    from_ocr: bool = False
    score: float = 0.0


class IngestRunStatus(StrEnum):
    RUNNING = "running"
    COMPLETED = "completed"
    PARTIAL = "partial"
    FAILED = "failed"


class IngestRun(BaseModel):
    """Audit record for one ingest run (one or many tenders)."""

    run_id: str
    status: IngestRunStatus = IngestRunStatus.RUNNING
    started_at: datetime = Field(default_factory=utcnow)
    finished_at: datetime | None = None
    force: bool = False
    make_briefs: bool = True
    tender_ids: list[str] = Field(default_factory=list)
    tenders_total: int = 0
    tenders_done: int = 0
    documents_new: int = 0
    documents_updated: int = 0
    documents_unchanged: int = 0
    documents_failed: int = 0
    chunks_written: int = 0
    ocr_pages: int = 0
    briefs_generated: int = 0
    briefs_failed: int = 0
    errors: list[str] = Field(default_factory=list)
    error_message: str | None = None
