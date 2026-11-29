"""Reads tender PDFs with PyMuPDF: page text, a scanned-page test and page images for OCR.

PyMuPDF is not thread-safe, so every call on a PDF runs on one shared worker thread. The event
loop stays free while a large file is parsed, and two documents never reach PyMuPDF at once.
"""

from __future__ import annotations

import asyncio
import functools
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pymupdf

from bid_setu.ingest.cleaning import clean_page_text

OCR_MAX_ALNUM = 50
"""A page with fewer letters and digits than this in its text layer may be a scan."""

OCR_MIN_IMAGE_COVERAGE = 0.3
"""...when pictures cover at least this share of the page (a blank page has none)."""

MAX_RENDER_SIDE_PX = 5000
"""Longest side of a page image sent to OCR (A4 at 300 dpi is 3508 px)."""

_PDF_EXECUTOR = ThreadPoolExecutor(max_workers=1, thread_name_prefix="bid-setu-pdf")


class PdfReadError(Exception):
    """The file cannot be opened as a readable PDF."""


@dataclass(frozen=True)
class PdfPage:
    page_no: int
    text: str
    alnum_count: int
    image_coverage: float
    needs_ocr: bool


async def _run[T](func: Callable[..., T], *args: Any) -> T:
    loop = asyncio.get_running_loop()
    return await loop.run_in_executor(_PDF_EXECUTOR, functools.partial(func, *args))


def _open_document(path: Path) -> tuple[pymupdf.Document, int]:
    # Open from memory, not from the path: PyMuPDF would keep the file open (locked on Windows)
    # after a failed open, and then a corrupt download could never be deleted and fetched again.
    try:
        document = pymupdf.open(stream=path.read_bytes(), filetype="pdf")
    except Exception as exc:
        raise PdfReadError(f"Cannot open the PDF: {exc}") from exc
    if document.needs_pass:
        document.close()
        raise PdfReadError("The PDF is password protected.")
    page_count = document.page_count
    if page_count == 0:
        document.close()
        raise PdfReadError("The PDF has no pages.")
    return document, page_count


def _alnum_count(text: str) -> int:
    return sum(1 for ch in text if ch.isalnum())


def _image_coverage(page: pymupdf.Page) -> float:
    """Share of the page area covered by pictures (0 to 1)."""
    area = page.rect.width * page.rect.height
    if area <= 0:
        return 0.0
    covered = 0.0
    for info in page.get_image_info():
        rect = pymupdf.Rect(info["bbox"]) & page.rect
        if rect.is_empty or rect.is_infinite:
            continue
        covered += rect.width * rect.height
    return min(1.0, covered / area)


def _read_pages(document: pymupdf.Document) -> list[PdfPage]:
    pages: list[PdfPage] = []
    for index in range(document.page_count):
        page = document.load_page(index)
        text = clean_page_text(page.get_text("text"))
        alnum = _alnum_count(text)
        coverage = _image_coverage(page) if alnum < OCR_MAX_ALNUM else 0.0
        pages.append(
            PdfPage(
                page_no=index + 1,
                text=text,
                alnum_count=alnum,
                image_coverage=coverage,
                needs_ocr=alnum < OCR_MAX_ALNUM and coverage >= OCR_MIN_IMAGE_COVERAGE,
            )
        )
    return pages


def _render_png(document: pymupdf.Document, page_no: int, dpi: int) -> bytes:
    page = document.load_page(page_no - 1)
    zoom = dpi / 72.0
    longest = max(page.rect.width, page.rect.height) * zoom
    if longest > MAX_RENDER_SIDE_PX:
        zoom *= MAX_RENDER_SIDE_PX / longest
    pixmap = page.get_pixmap(
        matrix=pymupdf.Matrix(zoom, zoom), colorspace=pymupdf.csGRAY, alpha=False
    )
    return pixmap.tobytes("png")


class PdfFile:
    """An open PDF. Create it with `PdfFile.open` and release it with `close`."""

    def __init__(self, document: pymupdf.Document, path: Path, page_count: int) -> None:
        self._document = document
        self.path = path
        self.page_count = page_count

    @classmethod
    async def open(cls, path: Path) -> PdfFile:
        document, page_count = await _run(_open_document, path)
        return cls(document, path, page_count)

    async def read_pages(self) -> list[PdfPage]:
        """Text of every page (cleaned) and whether the page looks like a scan that needs OCR."""
        return await _run(_read_pages, self._document)

    async def render_png(self, page_no: int, dpi: int) -> bytes:
        """A grayscale PNG of one page (page numbers start at 1)."""
        if not 1 <= page_no <= self.page_count:
            raise PdfReadError(f"Page {page_no} is outside the document ({self.page_count} pages).")
        return await _run(_render_png, self._document, page_no, dpi)

    async def close(self) -> None:
        await _run(self._document.close)
