"""The stored PDF and the page text endpoints that a document viewer needs."""

from __future__ import annotations

from typing import Any

from bid_setu.domain.documents import DocumentStatus, document_file_path
from bid_setu.domain.models import DocumentKind
from fakes import make_record, make_text_pdf
from gold_docs import NIT_PAGES, RFP_PAGES


def _record(env: Any, label: str = "RFP"):
    return next(r for r in env.documents.items.values() if r.label == label)


def _store_pdf(env: Any, record: Any) -> bytes:
    data = make_text_pdf(NIT_PAGES)
    path = document_file_path(env.settings.data_dir, env.tender.id, record.id)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return data


def _url(env: Any, record: Any, suffix: str) -> str:
    return f"/api/v1/tenders/{env.tender.id}/documents/{record.id}{suffix}"


# ----------------------------------------------------------------------------- the PDF file


async def test_the_document_list_says_which_pdfs_are_stored(ai):
    rows = (await ai.client.get(f"/api/v1/tenders/{ai.tender.id}/documents")).json()
    assert rows and all(r["file_available"] is False for r in rows)

    rfp = _record(ai)
    _store_pdf(ai, rfp)
    rows = (await ai.client.get(f"/api/v1/tenders/{ai.tender.id}/documents")).json()
    stored = {r["label"]: r["file_available"] for r in rows}
    assert stored["RFP"] is True
    assert stored["NIT"] is False


async def test_a_stored_pdf_is_served_inline_with_a_readable_name(ai):
    rfp = _record(ai)
    data = _store_pdf(ai, rfp)
    res = await ai.client.get(_url(ai, rfp, "/file"))
    assert res.status_code == 200
    assert res.headers["content-type"] == "application/pdf"
    disposition = res.headers["content-disposition"]
    assert (
        disposition.startswith("inline") and 'filename="2026_NHIDC_925785_1-RFP.pdf"' in disposition
    )
    assert res.content == data and res.content.startswith(b"%PDF")
    assert res.headers["accept-ranges"] == "bytes"


async def test_pdf_byte_ranges_are_supported_so_a_viewer_can_load_one_page_at_a_time(ai):
    rfp = _record(ai)
    data = _store_pdf(ai, rfp)
    res = await ai.client.get(_url(ai, rfp, "/file"), headers={"Range": "bytes=0-99"})
    assert res.status_code == 206
    assert res.headers["content-range"] == f"bytes 0-99/{len(data)}"
    assert res.content == data[:100]


async def test_a_pdf_that_is_not_stored_is_a_clear_404(ai):
    res = await ai.client.get(_url(ai, _record(ai), "/file"))
    assert res.status_code == 404
    assert "not stored on the server" in res.json()["error"]["message"]


async def test_a_failed_document_is_not_offered_even_if_a_file_is_left_behind(ai):
    rfp = _record(ai)
    _store_pdf(ai, rfp)
    ai.documents.items[rfp.id] = rfp.model_copy(update={"status": DocumentStatus.FAILED})
    rows = (await ai.client.get(f"/api/v1/tenders/{ai.tender.id}/documents")).json()
    assert {r["label"]: r["file_available"] for r in rows}["RFP"] is False
    assert (await ai.client.get(_url(ai, rfp, "/file"))).status_code == 404


async def test_unknown_foreign_and_path_like_document_ids_are_404(ai):
    base = f"/api/v1/tenders/{ai.tender.id}/documents"
    assert (await ai.client.get(f"{base}/doc_unknown/file")).status_code == 404
    assert (await ai.client.get(f"{base}/..%2F..%2Fsecret/file")).status_code == 404
    assert (await ai.client.get(f"{base}/doc_unknown/pages/1")).status_code == 404
    assert (
        await ai.client.get("/api/v1/tenders/tnd_missing/documents/doc_x/file")
    ).status_code == 404

    # a document that belongs to another tender is never served under this tender
    other, _ = make_record(
        ai.tender.model_copy(update={"id": "tnd_other"}),
        kind=DocumentKind.RFP,
        label="Other RFP",
        pages=["x"],
    )
    ai.documents.items[other.id] = other
    _store_pdf(ai, other)
    assert (await ai.client.get(f"{base}/{other.id}/file")).status_code == 404
    assert (await ai.client.get(f"{base}/{other.id}/pages/1")).status_code == 404


# ----------------------------------------------------------------------------- page text


async def test_the_text_read_from_a_page_is_returned(ai):
    rfp = _record(ai)
    res = await ai.client.get(_url(ai, rfp, "/pages/1"))
    assert res.status_code == 200
    body = res.json()
    assert body["text"] == RFP_PAGES[0]
    assert body["page_no"] == 1 and body["page_count"] == len(RFP_PAGES)
    assert body["label"] == "RFP" and body["kind"] == "rfp"
    assert body["from_ocr"] is False and body["unread"] is False


async def test_ocr_pages_and_unread_pages_are_flagged(ai):
    schedules, pages = make_record(
        ai.tender,
        kind=DocumentKind.SCHEDULES,
        label="Schedules",
        pages=["typed text", "scanned text", ""],
        order_index=5,
        ocr_pages=[2],
        unread_pages=[3],
    )
    ai.documents.items[schedules.id] = schedules
    ai.pages.add(pages)

    scanned = (await ai.client.get(_url(ai, schedules, "/pages/2"))).json()
    assert scanned["text"] == "scanned text" and scanned["from_ocr"] is True

    unread = (await ai.client.get(_url(ai, schedules, "/pages/3"))).json()
    assert unread["text"] == "" and unread["unread"] is True


async def test_a_page_outside_the_document_is_404_and_page_zero_is_rejected(ai):
    rfp = _record(ai)
    past_end = await ai.client.get(_url(ai, rfp, f"/pages/{len(RFP_PAGES) + 1}"))
    assert past_end.status_code == 404
    assert f"has {len(RFP_PAGES)} pages" in past_end.json()["error"]["message"]
    assert (await ai.client.get(_url(ai, rfp, "/pages/0"))).status_code == 422
    assert (await ai.client.get(_url(ai, rfp, "/pages/abc"))).status_code == 422


async def test_a_document_that_was_not_read_has_no_pages(ai):
    pending, _ = make_record(
        ai.tender, kind=DocumentKind.DCA, label="DCA", pages=["x"], order_index=7
    )
    ai.documents.items[pending.id] = pending.model_copy(
        update={"status": DocumentStatus.PENDING, "page_count": None}
    )
    res = await ai.client.get(_url(ai, pending, "/pages/1"))
    assert res.status_code == 404 and "not been read yet" in res.json()["error"]["message"]
