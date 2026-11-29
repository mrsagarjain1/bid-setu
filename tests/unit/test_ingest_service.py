"""Ingest: document records, the listing sync plan, and a full run over real synthetic PDFs."""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from pydantic import SecretStr

from bid_setu.core.config import Settings
from bid_setu.core.exceptions import (
    ConflictError,
    LlmError,
    NotFoundError,
    ScraperBlockedError,
    ValidationAppError,
)
from bid_setu.domain.documents import (
    PIPELINE_VERSION,
    DocumentStatus,
    IngestRunStatus,
    TenderDocumentRecord,
    make_document_id,
)
from bid_setu.domain.models import DocumentKind
from bid_setu.ingest.ocr import OcrError
from bid_setu.ingest.service import (
    MAX_ATTEMPTS,
    IngestService,
    build_chunks,
    build_document_records,
    build_embed_text,
    needs_work,
    pick_tender_ids,
    plan_listing_sync,
)
from fakes import (
    FakeHttp,
    FakeOcr,
    InMemoryChunks,
    InMemoryDocuments,
    InMemoryIngestRuns,
    InMemoryPages,
    InMemoryTenders,
    make_pdf,
    make_tender,
    make_text_pdf,
)

NIT_URL = "https://nhidcl.com/files/nit_11.pdf"
RFP_URL = "https://nhidcl.com/files/rfp_12.pdf"
C1_URL = "https://nhidcl.com/files/corrigendum_no_1.pdf"
C2_URL = "https://nhidcl.com/files/corrigendum_no_2.pdf"
DRAW_URL = "https://nhidcl.com/files/drawingvolumei_0.pdf"

NIT_TEXT = (
    "NOTICE INVITING TENDER. Estimated cost Rs. 3567.51 crore. Bid security Rs. 35,67,51,000."
)
RFP_TEXT = "SECTION-7 DATASHEET. Bid due date 25.10.2026 up to 1100 hours. Completion 60 months."
C1_TEXT = "CORRIGENDUM NO. 1. The bid due date is extended to 10.11.2026 up to 1100 hours IST."

FILES = {
    NIT_URL: make_text_pdf([NIT_TEXT, "Page two of the notice has more conditions for bidders."]),
    RFP_URL: make_text_pdf(
        [RFP_TEXT, "Eligibility needs net worth of Rs 356.75 crore.", "Forms and annexures."]
    ),
    C1_URL: make_pdf([(C1_TEXT, True)]),  # a picture of text: needs OCR
    C2_URL: make_text_pdf(["CORRIGENDUM NO. 2. The bid due date is extended to 25.11.2026."]),
}


def _tender(urls: tuple[str, ...] = (NIT_URL, RFP_URL, C1_URL, DRAW_URL)):
    kinds = {
        NIT_URL: (DocumentKind.NIT, "NIT"),
        RFP_URL: (DocumentKind.RFP, "RFP"),
        C1_URL: (DocumentKind.CORRIGENDUM, "Corrigendum No. 1"),
        C2_URL: (DocumentKind.CORRIGENDUM, "Corrigendum No. 2"),
        DRAW_URL: (DocumentKind.DRAWINGS, "Drawings"),
    }
    return make_tender(documents=[(*kinds[u], u) for u in urls])


def _settings(tmp_path: Path, **overrides: Any) -> Settings:
    base: dict[str, Any] = {
        "mongodb_uri": SecretStr("mongodb://localhost:27017"),
        "data_dir": tmp_path / "data",
        "_env_file": None,
    }
    return Settings(**{**base, **overrides})


class FakeBriefService:
    def __init__(self, *, configured: bool = True, error: Exception | None = None) -> None:
        self.llm_configured = configured
        self.error = error
        self.calls: list[tuple[str, bool]] = []

    async def generate(self, tender_id: str, *, force: bool = False):
        self.calls.append((tender_id, force))
        if self.error is not None:
            raise self.error
        return SimpleNamespace(regenerated=True)


class Env:
    def __init__(
        self,
        tmp_path: Path,
        *,
        tenders=None,
        files=None,
        http: FakeHttp | None = None,
        ocr: FakeOcr | None = None,
        brief: FakeBriefService | None = None,
        **settings: Any,
    ) -> None:
        self.tmp = tmp_path
        self.tender_repo = InMemoryTenders(tenders if tenders is not None else [_tender()])
        self.documents = InMemoryDocuments()
        self.pages = InMemoryPages()
        self.chunks = InMemoryChunks()
        self.runs = InMemoryIngestRuns()
        self.http = http or FakeHttp(dict(FILES if files is None else files))
        self.ocr = ocr or FakeOcr()
        self.brief = brief
        self.settings = _settings(tmp_path, **settings)
        self.service = IngestService(
            settings=self.settings,
            tenders=self.tender_repo,  # type: ignore[arg-type]
            documents=self.documents,  # type: ignore[arg-type]
            pages=self.pages,  # type: ignore[arg-type]
            chunks=self.chunks,  # type: ignore[arg-type]
            runs=self.runs,  # type: ignore[arg-type]
            ocr=self.ocr,  # type: ignore[arg-type]
            brief_service=brief,  # type: ignore[arg-type]
            http_factory=lambda _settings: self.http,  # type: ignore[arg-type,return-value]
        )

    @property
    def tender(self):
        return next(iter(self.tender_repo.items.values()))

    async def records(self) -> dict[str, TenderDocumentRecord]:
        return {r.url: r for r in await self.documents.list_for_tender(self.tender.id)}

    async def run(self, **kwargs: Any):
        return await self.service.run([self.tender.id], **kwargs)


# ----------------------------------------------------------------------------- pure helpers


def test_document_records_follow_the_listing_and_fix_kinds_and_labels():
    tender = make_tender(
        documents=[
            (DocumentKind.RFP, "RFP", "https://x/rfp_36_29.pdf"),
            (DocumentKind.RFP, "RFP", "https://x/dca_0.pdf"),
            (DocumentKind.RFP, "RFP", "https://x/tcs_drawings_0.pdf"),
            (DocumentKind.CORRIGENDUM, "Corrigendum No. 2", "https://x/c2.pdf"),
            (DocumentKind.CORRIGENDUM, "Corrigendum No. 2", "https://x/c2.pdf"),  # listed twice
        ]
    )
    records = build_document_records(tender)
    assert [r.kind for r in records] == [
        DocumentKind.RFP,
        DocumentKind.DCA,
        DocumentKind.DRAWINGS,
        DocumentKind.CORRIGENDUM,
    ]
    assert records[0].label == "RFP (rfp_36_29.pdf)" and records[1].label == "RFP (dca_0.pdf)"
    assert [r.status for r in records] == [
        DocumentStatus.PENDING,
        DocumentStatus.PENDING,
        DocumentStatus.SKIPPED,
        DocumentStatus.PENDING,
    ]
    assert records[3].corrigendum_no == 2 and records[0].corrigendum_no is None
    assert [r.order_index for r in records] == [0, 1, 2, 3]
    assert records[0].id == make_document_id(tender.id, "https://x/rfp_36_29.pdf")


def test_plan_adds_new_documents_keeps_read_ones_and_removes_the_missing():
    tender = _tender()
    first = build_document_records(tender)
    read = first[0].model_copy(
        update={"status": DocumentStatus.CHUNKED, "content_sha256": "abc", "pipeline_version": 1}
    )
    stale = first[1]
    existing = {read.id: read, stale.id: stale}

    wanted = [r for r in first if r.id != stale.id]  # the RFP was withdrawn from the portal
    plan = plan_listing_sync(existing, wanted)
    assert [r.id for r in plan.removed] == [stale.id]
    kept = next(r for r in plan.records if r.id == read.id)
    assert kept.status == DocumentStatus.CHUNKED and kept.content_sha256 == "abc"
    assert len(plan.records) == len(wanted)


def test_an_empty_listing_never_removes_documents():
    first = build_document_records(_tender())
    existing = {r.id: r for r in first}
    plan = plan_listing_sync(existing, [])
    assert plan.removed == [] and plan.records == []


def test_a_document_that_becomes_drawings_is_purged_and_one_that_stops_being_drawings_is_read():
    first = build_document_records(_tender())
    read = first[0].model_copy(update={"status": DocumentStatus.CHUNKED})
    as_drawings = read.model_copy(update={"kind": DocumentKind.DRAWINGS})
    plan = plan_listing_sync({read.id: read}, [as_drawings])
    assert plan.purge == [read] and plan.records[0].status == DocumentStatus.SKIPPED

    skipped = first[3]
    assert skipped.status == DocumentStatus.SKIPPED
    back = skipped.model_copy(update={"kind": DocumentKind.RFP, "status": DocumentStatus.PENDING})
    plan = plan_listing_sync({skipped.id: skipped}, [back])
    assert plan.records[0].status == DocumentStatus.PENDING and plan.purge == []


def test_an_unchanged_listing_gives_back_the_stored_records_untouched():
    records = build_document_records(_tender())
    existing = {r.id: r for r in records}
    plan = plan_listing_sync(existing, records)
    assert all(a == existing[a.id] for a in plan.records)


@pytest.mark.parametrize(
    ("status", "version", "attempts", "force", "expected"),
    [
        (DocumentStatus.PENDING, 0, 0, False, True),
        (DocumentStatus.CHUNKED, PIPELINE_VERSION, 0, False, False),
        (DocumentStatus.CHUNKED, PIPELINE_VERSION - 1, 0, False, True),
        (DocumentStatus.CHUNKED, PIPELINE_VERSION, 0, True, True),
        (DocumentStatus.FAILED, 0, 1, False, True),
        (DocumentStatus.FAILED, 0, MAX_ATTEMPTS, False, False),
        (DocumentStatus.FAILED, 0, MAX_ATTEMPTS, True, True),
        (DocumentStatus.SKIPPED, 0, 0, True, False),
    ],
)
def test_needs_work(status, version, attempts, force, expected):
    record = build_document_records(_tender())[0].model_copy(
        update={"status": status, "pipeline_version": version, "attempts": attempts}
    )
    assert needs_work(record, force=force) is expected


def test_embed_text_says_where_the_passage_comes_from():
    text = build_embed_text(
        tender_title="Tunnel on NH-244 " * 20,
        portal_tender_id="2026_NHIDC_925785_1",
        doc_label="RFP",
        kind=DocumentKind.RFP,
        heading="7.1 Datasheet",
        page_start=49,
        page_end=50,
        text="BID Due Date 25.10.2026",
    )
    header, body = text.split("\n\n", 1)
    assert "(2026_NHIDC_925785_1)" in header and "Document: RFP [rfp]" in header
    assert "Section: 7.1 Datasheet" in header and "Pages: 49-50" in header and "..." in header
    assert body == "BID Due Date 25.10.2026"


def test_chunks_get_new_ids_for_each_batch_and_keep_their_document_details():
    tender = _tender()
    record = build_document_records(tender)[2]
    from bid_setu.domain.documents import PageText

    pages = [
        PageText(
            doc_id=record.id, tender_id=tender.id, page_no=1, text="Bid due date is 10.11.2026."
        )
    ]
    one = build_chunks(tender, record, pages, max_words=100, overlap_words=10, batch_id="b1")
    two = build_chunks(tender, record, pages, max_words=100, overlap_words=10, batch_id="b2")
    assert one[0].id != two[0].id and one[0].batch_id == "b1"
    assert (one[0].doc_kind, one[0].corrigendum_no, one[0].doc_label) == (
        DocumentKind.CORRIGENDUM,
        1,
        "Corrigendum No. 1",
    )
    assert "Tender:" in one[0].embed_text and one[0].text in one[0].embed_text


# ----------------------------------------------------------------------------- a full run


async def test_first_run_reads_every_document_and_stores_pages_chunks_and_records(tmp_path):
    env = Env(tmp_path)
    run = await env.run(make_briefs=False)
    assert run.status == IngestRunStatus.COMPLETED
    assert (run.tenders_total, run.tenders_done) == (1, 1)
    assert (run.documents_new, run.documents_unchanged, run.documents_failed) == (3, 1, 0)
    assert run.chunks_written >= 3 and run.ocr_pages == 1

    records = await env.records()
    assert records[DRAW_URL].status == DocumentStatus.SKIPPED
    assert DRAW_URL not in env.http.downloads  # drawings are never downloaded
    nit = records[NIT_URL]
    assert nit.status == DocumentStatus.CHUNKED and nit.page_count == 2 and nit.chunk_count >= 1
    assert nit.pipeline_version == PIPELINE_VERSION and nit.attempts == 0 and nit.error is None
    assert nit.content_sha256 and nit.size_bytes and Path(nit.local_path).exists()
    assert Path(nit.local_path).parent.name == env.tender.id

    nit_pages = await env.pages.get_document_pages(nit.id)
    assert sorted(nit_pages) == [1, 2] and "35,67,51,000" in nit_pages[1].text
    assert env.runs.items[run.run_id].status == IngestRunStatus.COMPLETED


async def test_scanned_pages_are_read_by_ocr_and_marked(tmp_path):
    ocr = FakeOcr(
        ["CORRIGENDUM NO. 1\nThe bid due date is extended to 10.11.2026 up to 1100 hours IST."]
    )
    env = Env(tmp_path, ocr=ocr)
    await env.run(make_briefs=False)
    corrigendum = (await env.records())[C1_URL]
    assert ocr.calls == 1
    assert corrigendum.ocr_pages == [1] and corrigendum.unread_pages == []
    pages = await env.pages.get_document_pages(corrigendum.id)
    assert pages[1].ocr is True and "10.11.2026" in pages[1].text
    chunk = next(c for c in env.chunks.items.values() if c.doc_id == corrigendum.id)
    assert chunk.from_ocr is True and chunk.corrigendum_no == 1


async def test_without_ocr_scanned_pages_stay_unread_but_the_rest_is_kept(tmp_path):
    ocr = FakeOcr()
    ocr.available = False
    env = Env(tmp_path, ocr=ocr)
    run = await env.run(make_briefs=False)
    corrigendum = (await env.records())[C1_URL]
    assert corrigendum.status == DocumentStatus.CHUNKED
    assert (
        corrigendum.unread_pages == [1]
        and corrigendum.ocr_pages == []
        and corrigendum.chunk_count == 0
    )
    assert run.ocr_pages == 0 and run.status == IngestRunStatus.COMPLETED
    assert (await env.records())[NIT_URL].chunk_count >= 1


async def test_ocr_can_be_turned_off_in_settings(tmp_path):
    env = Env(tmp_path, ocr_enabled=False)
    await env.run(make_briefs=False)
    assert env.ocr.calls == 0 and (await env.records())[C1_URL].unread_pages == [1]


async def test_pages_beyond_the_ocr_limit_and_pages_ocr_fails_on_are_listed_as_unread(tmp_path):
    scans = make_pdf([(f"Scanned page number {n} with some words", True) for n in range(1, 6)])
    failing = {1}  # the second OCR call, which is for page 2

    def read(index: int) -> str:
        if index in failing:
            raise OcrError("Tesseract exited with code 1")
        return f"Text of a scanned page {index} with enough letters and digits to keep 12345"

    env = Env(
        tmp_path,
        tenders=[make_tender(documents=[(DocumentKind.NIT, "NIT", NIT_URL)])],
        files={NIT_URL: scans},
        ocr=FakeOcr(read),
        ocr_max_pages_per_document=3,
    )
    await env.run(make_briefs=False)
    record = (await env.records())[NIT_URL]
    assert env.ocr.calls == 3  # only the first three scanned pages are sent to OCR
    assert record.ocr_pages == [1, 3]
    assert record.unread_pages == [
        2,
        4,
        5,
    ]  # page 2 failed in OCR, pages 4 and 5 are over the limit
    assert record.status == DocumentStatus.CHUNKED and record.chunk_count >= 1


async def test_a_blank_ocr_result_is_kept_as_an_empty_page(tmp_path):
    env = Env(tmp_path, ocr=FakeOcr(["..."]))
    await env.run(make_briefs=False)
    record = (await env.records())[C1_URL]
    pages = await env.pages.get_document_pages(record.id)
    assert pages[1].text == "" and record.chunk_count == 0 and record.ocr_pages == [1]


async def test_a_second_run_downloads_and_reads_nothing(tmp_path):
    env = Env(tmp_path)
    await env.run(make_briefs=False)
    seen = list(env.http.downloads)
    again = await env.run(make_briefs=False)
    assert env.http.downloads == seen
    assert (again.documents_new, again.documents_updated, again.documents_unchanged) == (0, 0, 4)
    assert again.chunks_written == 0 and again.status == IngestRunStatus.COMPLETED


async def test_a_new_corrigendum_on_the_portal_is_the_only_thing_downloaded(tmp_path):
    env = Env(tmp_path)
    await env.run(make_briefs=False)
    before = len(env.http.downloads)
    env.tender_repo.items[env.tender.id] = _tender((NIT_URL, RFP_URL, C1_URL, C2_URL, DRAW_URL))
    run = await env.run(make_briefs=False)
    assert env.http.downloads[before:] == [C2_URL]
    assert (run.documents_new, run.documents_unchanged) == (1, 4)


async def test_a_document_taken_off_the_portal_loses_its_text_chunks_and_file(tmp_path):
    env = Env(tmp_path)
    await env.run(make_briefs=False)
    gone = (await env.records())[RFP_URL]
    path = Path(gone.local_path)
    assert path.exists()
    env.tender_repo.items[env.tender.id] = _tender((NIT_URL, C1_URL))
    await env.run(make_briefs=False)
    assert RFP_URL not in await env.records()
    assert await env.pages.get_document_pages(gone.id) == {}
    assert all(c.doc_id != gone.id for c in env.chunks.items.values())
    assert not path.exists()


async def test_a_tender_with_no_listed_documents_keeps_what_it_has(tmp_path):
    env = Env(tmp_path)
    await env.run(make_briefs=False)
    env.tender_repo.items[env.tender.id] = make_tender()  # the detail page failed: no documents
    await env.run(make_briefs=False)
    assert len(await env.records()) == 4 and len(env.chunks.items) > 0


async def test_one_failing_document_does_not_stop_the_others_and_is_retried_next_time(tmp_path):
    files = {u: b for u, b in FILES.items() if u != RFP_URL}
    env = Env(tmp_path, files=files)
    run = await env.run(make_briefs=False)
    assert run.status == IngestRunStatus.PARTIAL and run.documents_failed == 1
    rfp = (await env.records())[RFP_URL]
    assert rfp.status == DocumentStatus.FAILED and "404" in rfp.error and rfp.attempts == 1
    assert any("RFP" in e and "404" in e for e in run.errors)
    assert (await env.records())[NIT_URL].status == DocumentStatus.CHUNKED

    env.http.files[RFP_URL] = FILES[RFP_URL]  # the portal fixed the file
    fixed = await env.run(make_briefs=False)
    assert fixed.status == IngestRunStatus.COMPLETED and fixed.documents_new == 1
    rfp = (await env.records())[RFP_URL]
    assert rfp.status == DocumentStatus.CHUNKED and rfp.attempts == 0 and rfp.error is None


async def test_a_document_that_keeps_failing_is_left_alone_until_force(tmp_path):
    files = {u: b for u, b in FILES.items() if u != RFP_URL}
    env = Env(tmp_path, files=files)
    for _ in range(MAX_ATTEMPTS):
        await env.run(make_briefs=False)
    count = env.http.downloads.count(RFP_URL)
    assert count == MAX_ATTEMPTS
    await env.run(make_briefs=False)
    assert env.http.downloads.count(RFP_URL) == count  # no more attempts
    await env.run(make_briefs=False, force=True)
    assert env.http.downloads.count(RFP_URL) == count + 1


async def test_a_file_that_is_not_a_readable_pdf_fails_and_is_downloaded_again_next_time(tmp_path):
    env = Env(
        tmp_path,
        tenders=[make_tender(documents=[(DocumentKind.NIT, "NIT", NIT_URL)])],
        files={NIT_URL: b"%PDF-1.4\nthis is not really a pdf\n"},
    )
    run = await env.run(make_briefs=False)
    record = (await env.records())[NIT_URL]
    assert run.documents_failed == 1 and record.status == DocumentStatus.FAILED
    assert "PdfReadError" in record.error
    assert not Path(env.service.document_path(env.tender.id, record.id)).exists()
    env.http.files[NIT_URL] = FILES[NIT_URL]
    await env.run(make_briefs=False)
    assert (await env.records())[NIT_URL].status == DocumentStatus.CHUNKED
    assert env.http.downloads.count(NIT_URL) == 2


async def test_force_downloads_and_reads_everything_again_and_remakes_the_brief(tmp_path):
    brief = FakeBriefService()
    env = Env(tmp_path, brief=brief)
    await env.run()
    first_downloads = len(env.http.downloads)
    run = await env.run(force=True)
    assert len(env.http.downloads) == first_downloads * 2
    assert run.documents_updated == 3 and run.documents_new == 0
    assert brief.calls == [(env.tender.id, False), (env.tender.id, True)]


async def test_old_chunks_are_replaced_not_piled_up(tmp_path):
    env = Env(tmp_path)
    await env.run(make_briefs=False)
    count = len(env.chunks.items)
    await env.run(make_briefs=False, force=True)
    assert len(env.chunks.items) == count


async def test_a_captcha_on_a_download_stops_the_remaining_downloads(tmp_path):
    blocked = ScraperBlockedError("CAPTCHA", block_kind="captcha", url=NIT_URL)
    http = FakeHttp(dict(FILES), errors={NIT_URL: blocked})
    env = Env(tmp_path, http=http, ingest_download_concurrency=1)
    run = await env.run(make_briefs=False)
    assert run.status == IngestRunStatus.PARTIAL
    assert run.error_message and "Stopped early" in run.error_message
    assert http.downloads == [NIT_URL]  # nothing else was tried after the gate appeared
    assert (await env.records())[NIT_URL].status == DocumentStatus.FAILED


async def test_downloads_never_exceed_the_configured_parallelism(tmp_path):
    active = 0
    peak = 0

    class CountingHttp(FakeHttp):
        async def download_file(self, url, dest, **kwargs):
            nonlocal active, peak
            active += 1
            peak = max(peak, active)
            await asyncio.sleep(0.02)
            try:
                return await super().download_file(url, dest, **kwargs)
            finally:
                active -= 1

    tenders = [
        make_tender(
            portal_id=f"2026_T_{n}",
            documents=[
                (DocumentKind.NIT, "NIT", NIT_URL + f"?t={n}"),
                (DocumentKind.RFP, "RFP", RFP_URL + f"?t={n}"),
            ],
        )
        for n in range(4)
    ]
    files = {}
    for n in range(4):
        files[NIT_URL + f"?t={n}"] = FILES[NIT_URL]
        files[RFP_URL + f"?t={n}"] = FILES[RFP_URL]
    env = Env(
        tmp_path,
        tenders=tenders,
        http=CountingHttp(files),
        ingest_download_concurrency=2,
        ingest_tender_concurrency=4,
    )
    run = await env.service.run([t.id for t in tenders], make_briefs=False)
    assert run.status == IngestRunStatus.COMPLETED and run.tenders_done == 4
    assert run.documents_new == 8
    assert 1 <= peak <= 2


# ----------------------------------------------------------------------------- briefs and the run slot


async def test_briefs_are_made_after_the_documents_are_read(tmp_path):
    brief = FakeBriefService()
    env = Env(tmp_path, brief=brief)
    run = await env.run()
    assert brief.calls == [(env.tender.id, False)] and run.briefs_generated == 1


async def test_briefs_are_skipped_when_asked_or_when_there_is_no_key(tmp_path):
    asked = FakeBriefService()
    await Env(tmp_path / "a", brief=asked).run(make_briefs=False)
    no_key = FakeBriefService(configured=False)
    run = await Env(tmp_path / "b", brief=no_key).run()
    assert asked.calls == [] and no_key.calls == [] and run.briefs_generated == 0


async def test_a_failed_brief_is_counted_but_the_documents_stay_read(tmp_path):
    brief = FakeBriefService(error=LlmError("model down"))
    env = Env(tmp_path, brief=brief)
    run = await env.run()
    assert run.briefs_failed == 1 and run.status == IngestRunStatus.PARTIAL
    assert any("model down" in e for e in run.errors)
    assert (await env.records())[NIT_URL].status == DocumentStatus.CHUNKED


async def test_a_tender_with_nothing_to_summarise_is_not_an_error(tmp_path):
    brief = FakeBriefService(error=ValidationAppError("No readable NIT or RFP"))
    run = await Env(tmp_path, brief=brief).run()
    assert run.briefs_failed == 0 and run.status == IngestRunStatus.COMPLETED


async def test_an_unknown_tender_is_reported_and_the_others_still_run(tmp_path):
    env = Env(tmp_path)
    run = await env.service.run(["tnd_missing", env.tender.id], make_briefs=False)
    assert run.tenders_done == 2 and run.status == IngestRunStatus.PARTIAL
    assert any("tnd_missing" in e for e in run.errors)
    assert (await env.records())[NIT_URL].status == DocumentStatus.CHUNKED


async def test_start_returns_at_once_and_only_one_run_can_be_active(tmp_path):
    gate = asyncio.Event()

    class WaitingHttp(FakeHttp):
        async def download_file(self, url, dest, **kwargs):
            await gate.wait()
            return await super().download_file(url, dest, **kwargs)

    env = Env(tmp_path, http=WaitingHttp(dict(FILES)))
    started = await env.service.start([env.tender.id], make_briefs=False)
    assert started.status == IngestRunStatus.RUNNING and env.service.busy is True
    with pytest.raises(ConflictError):
        await env.service.start([env.tender.id])
    with pytest.raises(ConflictError):
        await env.service.run([env.tender.id])
    gate.set()
    await asyncio.gather(*env.service._background)
    assert env.service.busy is False
    finished = await env.runs.get(started.run_id)
    assert finished.status == IngestRunStatus.COMPLETED and finished.finished_at is not None
    assert (await env.service.run([env.tender.id], make_briefs=False)).documents_unchanged == 4


async def test_shutdown_cancels_a_running_ingest_and_frees_the_slot(tmp_path):
    release = asyncio.Event()

    class HangingHttp(FakeHttp):
        async def download_file(self, url, dest, **kwargs):
            await release.wait()
            raise AssertionError("not reached")

    env = Env(tmp_path, http=HangingHttp(dict(FILES)))
    started = await env.service.start([env.tender.id], make_briefs=False)
    await asyncio.sleep(0.02)
    await env.service.shutdown()
    assert env.service.busy is False
    assert (await env.runs.get(started.run_id)).status == IngestRunStatus.FAILED


async def test_the_stored_pages_have_running_headers_removed(tmp_path):
    pages = [
        f"NHIDCL Tender Document Header\nClause {n} says that the contractor shall do item {n} carefully\nPage {n} of 12"
        for n in range(1, 13)
    ]
    env = Env(
        tmp_path,
        tenders=[make_tender(documents=[(DocumentKind.RFP, "RFP", RFP_URL)])],
        files={RFP_URL: make_text_pdf(pages)},
    )
    await env.run(make_briefs=False)
    record = (await env.records())[RFP_URL]
    stored = await env.pages.get_document_pages(record.id)
    assert "Header" not in stored[5].text and "of 12" not in stored[5].text
    assert "Clause 5 says" in stored[5].text


# ----------------------------------------------------------------------------- picking tenders


async def test_pick_tender_ids_accepts_ids_and_portal_ids_and_rejects_unknown_ones():
    tender = make_tender()
    repo = InMemoryTenders([tender])
    assert await pick_tender_ids(
        repo, tender_refs=[tender.id, tender.portal_tender_id], limit=None
    ) == [tender.id]
    with pytest.raises(NotFoundError):
        await pick_tender_ids(repo, tender_refs=["nope"], limit=None)
    assert await pick_tender_ids(repo, tender_refs=None, limit=5) == [tender.id]
