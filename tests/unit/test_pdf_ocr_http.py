"""PDF reading, OCR and the streaming download, using synthetic PDFs and a fake HTTP stream."""

from __future__ import annotations

import asyncio
import hashlib
import time
from pathlib import Path
from typing import Any

import primp
import pymupdf
import pytest
from pydantic import SecretStr
from tenacity import wait_none

from bid_setu.core.config import Settings
from bid_setu.core.exceptions import DocumentDownloadError, ScraperBlockedError
from bid_setu.ingest.ocr import OcrError, TesseractOcr, find_tesseract
from bid_setu.ingest.pdf import PdfFile, PdfReadError
from bid_setu.scraper.http import PoliteHttpClient
from fakes import make_pdf, make_text_pdf

HAS_TESSERACT = find_tesseract() is not None
PAGE_ONE = "SECTION-7 DATASHEET. The bid security shall be Rs. 35,67,51,000 for this work."
PAGE_TWO = "Completion period is sixty months from the appointed date of the contract."


# ----------------------------------------------------------------------------- PDF reading


async def test_pdf_pages_are_read_cleaned_and_numbered_from_one(tmp_path: Path):
    path = tmp_path / "text.pdf"
    path.write_bytes(make_text_pdf([PAGE_ONE, PAGE_TWO]))
    pdf = await PdfFile.open(path)
    try:
        pages = await pdf.read_pages()
    finally:
        await pdf.close()
    assert pdf.page_count == 2
    assert [p.page_no for p in pages] == [1, 2]
    assert "35,67,51,000" in pages[0].text and "sixty months" in pages[1].text
    assert not any(p.needs_ocr for p in pages)


async def test_a_picture_of_text_is_flagged_for_ocr_and_can_be_rendered(tmp_path: Path):
    path = tmp_path / "mixed.pdf"
    path.write_bytes(make_pdf([(PAGE_ONE, False), (PAGE_TWO, True)]))
    pdf = await PdfFile.open(path)
    try:
        pages = await pdf.read_pages()
        png = await pdf.render_png(2, 150)
        with pytest.raises(PdfReadError):
            await pdf.render_png(3, 150)
    finally:
        await pdf.close()
    assert [p.needs_ocr for p in pages] == [False, True]
    assert pages[1].image_coverage >= 0.9 and pages[1].alnum_count < 50
    assert png.startswith(b"\x89PNG")


async def test_a_blank_page_is_not_sent_to_ocr(tmp_path: Path):
    document = pymupdf.open()
    document.new_page()
    path = tmp_path / "blank.pdf"
    document.save(path)
    document.close()
    pdf = await PdfFile.open(path)
    try:
        (page,) = await pdf.read_pages()
    finally:
        await pdf.close()
    assert page.needs_ocr is False and page.text == ""


async def test_unreadable_and_protected_files_raise_a_clear_error(tmp_path: Path):
    bad = tmp_path / "bad.pdf"
    bad.write_bytes(b"this is not a pdf")
    with pytest.raises(PdfReadError, match="Cannot open"):
        await PdfFile.open(bad)

    document = pymupdf.open()
    document.new_page()
    locked = tmp_path / "locked.pdf"
    document.save(locked, encryption=pymupdf.PDF_ENCRYPT_AES_256, user_pw="u", owner_pw="o")
    document.close()
    with pytest.raises(PdfReadError, match="password"):
        await PdfFile.open(locked)


async def test_two_documents_can_be_read_at_the_same_time(tmp_path: Path):
    paths = []
    for index in range(4):
        path = tmp_path / f"doc{index}.pdf"
        path.write_bytes(make_text_pdf([f"Document number {index} has this text on page one."] * 3))
        paths.append(path)

    async def read(path: Path) -> str:
        pdf = await PdfFile.open(path)
        try:
            return (await pdf.read_pages())[0].text
        finally:
            await pdf.close()

    texts = await asyncio.gather(*(read(p) for p in paths))
    assert [t.split()[2] for t in texts] == ["0", "1", "2", "3"]


# ----------------------------------------------------------------------------- OCR


def test_find_tesseract_ignores_a_path_that_does_not_exist(tmp_path: Path):
    assert find_tesseract(str(tmp_path / "no_such_tesseract.exe")) is None


async def test_ocr_without_the_program_says_so():
    ocr = TesseractOcr(command=r"C:\no\such\tesseract.exe")
    assert ocr.available is False
    with pytest.raises(OcrError, match="not installed"):
        await ocr.recognize(b"\x89PNG")


@pytest.mark.skipif(not HAS_TESSERACT, reason="Tesseract is not installed")
async def test_ocr_reads_a_scanned_page_through_stdin_and_through_a_file(tmp_path: Path):
    path = tmp_path / "scan.pdf"
    path.write_bytes(make_pdf([(PAGE_ONE, True)]))
    pdf = await PdfFile.open(path)
    try:
        png = await pdf.render_png(1, 300)
    finally:
        await pdf.close()
    ocr = TesseractOcr(concurrency=2, timeout_seconds=120)
    text = await ocr.recognize(png)
    assert "35,67,51,000" in text.replace(" ", "") or "35,67,51,000" in text
    assert "DATASHEET" in text.upper()
    # the file path works too (used when a platform cannot read an image from stdin)
    ocr._stdin_works = False
    assert "DATASHEET" in (await ocr.recognize(png)).upper()


@pytest.mark.skipif(not HAS_TESSERACT, reason="Tesseract is not installed")
async def test_ocr_reports_a_corrupt_image_and_a_timeout():
    ocr = TesseractOcr(timeout_seconds=120)
    with pytest.raises(OcrError):
        await ocr.recognize(b"not an image")
    # a limit this small cannot be met by starting a process
    with pytest.raises(OcrError, match="did not finish"):
        await TesseractOcr(timeout_seconds=0.001).recognize(b"\x89PNG\r\n\x1a\n")


@pytest.mark.skipif(not HAS_TESSERACT, reason="Tesseract is not installed")
async def test_ocr_falls_back_to_a_thread_when_the_loop_cannot_start_processes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    path = tmp_path / "scan.pdf"
    path.write_bytes(make_pdf([(PAGE_TWO, True)]))
    pdf = await PdfFile.open(path)
    try:
        png = await pdf.render_png(1, 300)
    finally:
        await pdf.close()

    async def refuse(*_args: Any, **_kwargs: Any):
        raise NotImplementedError

    monkeypatch.setattr(asyncio, "create_subprocess_exec", refuse)
    text = await TesseractOcr().recognize(png)
    assert "sixty" in text.lower()


# ----------------------------------------------------------------------------- download


class FakeResponse:
    def __init__(
        self,
        chunks: list[bytes],
        *,
        status: int = 200,
        content_type: str = "application/pdf",
        content_length: int | None = None,
        fail_after: int | None = None,
    ) -> None:
        self._chunks = chunks
        self.status_code = status
        self.url = "https://nhidcl.com/files/a.pdf"
        self.headers = {"Content-Type": content_type}
        if content_length is not None:
            self.headers["Content-Length"] = str(content_length)
        self._fail_after = fail_after
        self.closed = False

    def aiter_bytes(self, chunk_size: int | None = None):
        async def generate():
            for index, chunk in enumerate(self._chunks):
                if self._fail_after is not None and index >= self._fail_after:
                    raise primp.BodyError("connection reset")
                yield chunk

        return generate()

    async def aclose(self) -> None:
        self.closed = True


class FakeClient:
    def __init__(self, responses: list[Any]) -> None:
        self.responses = list(responses)
        self.calls: list[dict[str, Any]] = []

    async def get(self, url: str, **kwargs: Any) -> FakeResponse:
        self.calls.append({"url": url, **kwargs})
        item = self.responses.pop(0)
        if isinstance(item, BaseException):
            raise item
        return item


def _http(
    responses: list[Any], monkeypatch: pytest.MonkeyPatch, *, delay: float = 0.2
) -> tuple[PoliteHttpClient, FakeClient]:
    monkeypatch.setattr(
        PoliteHttpClient,
        "_download_once",
        PoliteHttpClient._download_once.retry_with(wait=wait_none()),  # no real waiting
    )
    settings = Settings(
        mongodb_uri=SecretStr("mongodb://localhost:27017"),
        scraper_request_delay_seconds=delay,
        _env_file=None,
    )
    http = PoliteHttpClient(settings)
    fake = FakeClient(responses)
    http._client = fake  # type: ignore[assignment]
    return http, fake


PDF_BYTES = b"%PDF-1.7\n" + b"x" * 5000 + b"\n%%EOF"


async def _download(http: PoliteHttpClient, dest: Path, *, max_bytes: int = 10_000_000):
    return await http.download_file(
        "https://nhidcl.com/files/a.pdf", dest, timeout_seconds=30, max_bytes=max_bytes
    )


async def test_download_streams_to_disk_and_reports_size_and_hash(tmp_path, monkeypatch):
    half = len(PDF_BYTES) // 2
    response = FakeResponse([PDF_BYTES[:half], PDF_BYTES[half:]], content_length=len(PDF_BYTES))
    http, fake = _http([response], monkeypatch)
    dest = tmp_path / "docs" / "a.pdf"
    fetched = await _download(http, dest)
    assert dest.read_bytes() == PDF_BYTES
    assert fetched.size_bytes == len(PDF_BYTES)
    assert fetched.content_sha256 == hashlib.sha256(PDF_BYTES).hexdigest()
    assert not Path(str(dest) + ".part").exists()
    assert response.closed is True
    assert fake.calls[0]["stream"] is True and fake.calls[0]["timeout"] == 30


async def test_download_refuses_a_file_over_the_limit_by_header_and_while_streaming(
    tmp_path, monkeypatch
):
    http, _ = _http([FakeResponse([PDF_BYTES], content_length=len(PDF_BYTES))], monkeypatch)
    with pytest.raises(DocumentDownloadError, match="above"):
        await _download(http, tmp_path / "a.pdf", max_bytes=1000)

    chunks = [PDF_BYTES[:3000], b"y" * 3000]
    http, _ = _http([FakeResponse(chunks)], monkeypatch)
    with pytest.raises(DocumentDownloadError, match="larger than"):
        await _download(http, tmp_path / "b.pdf", max_bytes=4000)
    assert list(tmp_path.glob("*")) == []  # no half-written file is left


async def test_download_rejects_html_pages_and_files_that_are_not_pdfs(tmp_path, monkeypatch):
    html = FakeResponse([b"<html><body>Welcome</body></html>"], content_type="text/html")
    http, _ = _http([html], monkeypatch)
    with pytest.raises(DocumentDownloadError, match="web page"):
        await _download(http, tmp_path / "a.pdf")

    liar = FakeResponse([b"PK\x03\x04" + b"z" * 3000], content_type="application/pdf")
    http, _ = _http([liar], monkeypatch)
    with pytest.raises(DocumentDownloadError, match="not a PDF"):
        await _download(http, tmp_path / "b.pdf")

    http, _ = _http([FakeResponse([])], monkeypatch)
    with pytest.raises(DocumentDownloadError, match="empty"):
        await _download(http, tmp_path / "c.pdf")
    assert list(tmp_path.glob("*")) == []


async def test_download_recognises_a_captcha_or_maintenance_gate(tmp_path, monkeypatch):
    gate = FakeResponse(
        [b"<html><title>Just a moment...</title><body>__cf_chl_opt</body></html>"],
        status=403,
        content_type="text/html",
    )
    http, _ = _http([gate], monkeypatch)
    with pytest.raises(ScraperBlockedError) as raised:
        await _download(http, tmp_path / "a.pdf")
    assert raised.value.block_kind == "captcha"

    maintenance = FakeResponse(
        [b"<html><title>Portal Maintenance</title></html>"], content_type="text/html"
    )
    http, _ = _http([maintenance], monkeypatch)
    with pytest.raises(ScraperBlockedError) as raised:
        await _download(http, tmp_path / "b.pdf")
    assert raised.value.block_kind == "maintenance"


async def test_download_reports_a_missing_file(tmp_path, monkeypatch):
    http, fake = _http(
        [FakeResponse([b"Not found"], status=404, content_type="text/html")], monkeypatch
    )
    with pytest.raises(DocumentDownloadError, match="HTTP 404"):
        await _download(http, tmp_path / "a.pdf")
    assert len(fake.calls) == 1  # a 404 is not retried


async def test_download_retries_a_server_error_and_a_broken_stream(tmp_path, monkeypatch):
    http, fake = _http(
        [
            FakeResponse([b"oops"], status=503, content_type="text/html"),
            FakeResponse([PDF_BYTES[:100], PDF_BYTES[100:]], fail_after=1),
            FakeResponse([PDF_BYTES]),
        ],
        monkeypatch,
    )
    dest = tmp_path / "a.pdf"
    fetched = await _download(http, dest)
    assert len(fake.calls) == 3 and fetched.size_bytes == len(PDF_BYTES)
    assert dest.read_bytes() == PDF_BYTES
    assert not Path(str(dest) + ".part").exists()


async def test_download_retries_a_timeout(tmp_path, monkeypatch):
    http, fake = _http([primp.TimeoutError("slow"), FakeResponse([PDF_BYTES])], monkeypatch)
    fetched = await _download(http, tmp_path / "a.pdf")
    assert len(fake.calls) == 2 and fetched.size_bytes == len(PDF_BYTES)


async def test_download_gives_up_after_three_failed_attempts(tmp_path, monkeypatch):
    http, fake = _http([primp.ConnectError("no route")] * 3, monkeypatch)
    with pytest.raises(DocumentDownloadError, match="after retries"):
        await _download(http, tmp_path / "a.pdf")
    assert len(fake.calls) == 3


async def test_requests_from_several_tasks_are_spaced_by_the_politeness_delay(monkeypatch):
    http, _ = _http([], monkeypatch, delay=0.3)
    started: list[float] = []

    async def take_turn() -> None:
        await http._sleep_politely()
        started.append(time.monotonic())

    await asyncio.gather(*(take_turn() for _ in range(3)))
    gaps = [b - a for a, b in zip(started, started[1:], strict=False)]
    assert all(gap >= 0.27 for gap in gaps), gaps
