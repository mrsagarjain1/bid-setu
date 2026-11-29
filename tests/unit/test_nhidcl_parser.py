"""Unit tests for pure NHIDCL HTML parsers against saved real portal fixtures."""

from datetime import UTC, datetime
from pathlib import Path

from pnc_bidding.domain.models import DocumentKind, TenderStatus
from pnc_bidding.scraper.sources.nhidcl.parser import (
    parse_ist_datetime,
    parse_nhidcl_detail,
    parse_nhidcl_listing,
)
from pnc_bidding.scraper.sources.nhidcl.scraper import build_nhidcl_tender

FIXTURES = Path(__file__).resolve().parent.parent / "fixtures"


def test_parse_ist_datetime_converts_to_utc():
    dt = parse_ist_datetime("16-12-2026 15:00:00")
    assert dt == datetime(2026, 12, 16, 9, 30, 0, tzinfo=UTC)


def test_parse_nhidcl_listing_fixture():
    html = (FIXTURES / "nhidcl_list_p0.html").read_text(encoding="utf-8")
    page = parse_nhidcl_listing(html)

    assert len(page.rows) == 9
    first = page.rows[0]
    assert first.portal_tender_id == "2026_NHIDC_926968_1"
    assert first.source_key == "2026_NHIDC_926968_1"
    assert first.state == "Arunachal Pradesh"
    assert first.closing_at == datetime(2026, 12, 16, 9, 30, 0, tzinfo=UTC)
    assert first.detail_url.startswith("https://nhidcl.com/en/tender/")

    # Row 6 has an empty Tender ID on NHIDCL — parser must still produce a stable slug key
    blank_id_row = page.rows[5]
    assert blank_id_row.portal_tender_id is None
    assert blank_id_row.source_key.startswith("slug:")
    assert "ukhrul" in blank_id_row.source_key


def test_parse_nhidcl_detail_fixture():
    html = (FIXTURES / "nhidcl_detail.html").read_text(encoding="utf-8")
    detail = parse_nhidcl_detail(html)

    assert detail.external_node_id == "7704"
    assert detail.portal_tender_id == "2026_NHIDC_926968_1"
    assert detail.state == "Arunachal Pradesh"
    assert detail.published_at == datetime(2026, 9, 21, 4, 30, 0, tzinfo=UTC)
    assert detail.original_closing_at == datetime(2026, 12, 16, 9, 30, 0, tzinfo=UTC)
    assert detail.revised_closing_at == datetime(2026, 12, 16, 9, 30, 0, tzinfo=UTC)
    assert detail.technical_opening_at == datetime(2026, 12, 17, 9, 30, 0, tzinfo=UTC)
    assert detail.has_corrigendum is True

    doc_kinds = [d.kind for d in detail.documents]
    assert DocumentKind.NIT in doc_kinds
    assert DocumentKind.RFP in doc_kinds
    assert doc_kinds.count(DocumentKind.CORRIGENDUM) == 2
    assert all(d.url.startswith("https://nhidcl.com/") for d in detail.documents)


def test_build_nhidcl_tender_computes_active_and_expired():
    list_html = (FIXTURES / "nhidcl_list_p0.html").read_text(encoding="utf-8")
    detail_html = (FIXTURES / "nhidcl_detail.html").read_text(encoding="utf-8")
    page = parse_nhidcl_listing(list_html)
    detail = parse_nhidcl_detail(detail_html)

    ref_now = datetime(2026, 11, 29, 8, 0, tzinfo=UTC)
    active_tender = build_nhidcl_tender(page.rows[0], detail, now=ref_now)
    assert active_tender.status == TenderStatus.ACTIVE
    assert active_tender.is_road_related is True
    assert active_tender.id.startswith("tnd_")
    assert len(active_tender.documents) == 4

    # Row 9 has due date 16-11-2026 which is expired relative to 29-11-2026
    expired_tender = build_nhidcl_tender(page.rows[8], None, now=ref_now)
    assert expired_tender.status == TenderStatus.EXPIRED
    assert expired_tender.is_road_related is True
