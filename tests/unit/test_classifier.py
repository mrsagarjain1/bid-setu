"""Unit tests for road-construction classification and AI text formatting."""

from datetime import UTC, datetime

from pnc_bidding.domain.classifier import build_text_for_ai, classify_tender
from pnc_bidding.domain.models import DocumentKind, TenderDocument


def test_classifies_highway_consultancy_tender():
    title = (
        "Consultancy Services for Authority’s Engineer for supervision of Construction of road "
        "Frontier Highway (NH-913) projects in the state of Arunachal Pradesh."
    )
    res = classify_tender(title)
    assert res.is_road_related is True
    assert res.category == "road_construction"
    assert "highway-construction" in res.subcategories
    assert "road-construction" in res.subcategories
    assert "consultancy-supervision" in res.subcategories


def test_classifies_tunnel_and_approach_road_tender():
    title = (
        "Construction of Uni-directional Sudhmahadev – Dranga Twin Tube Tunnels "
        "and its approach roads in J&K"
    )
    res = classify_tender(title)
    assert res.is_road_related is True
    assert "bridges-tunnels" in res.subcategories
    assert "road-construction" in res.subcategories


def test_classifies_widening_paved_shoulder_tender():
    title = (
        "Widening and development of existing carriageway into 2-Lane with paved shoulder "
        "configuration along NH-717A"
    )
    res = classify_tender(title)
    assert res.is_road_related is True
    assert "widening-upgradation" in res.subcategories
    assert "highway-construction" in res.subcategories


def test_excludes_non_road_office_lease_and_records_management():
    lease = classify_tender("NOTICE INVITING BID FOR LEASE OF OFFICE PREMISES OF NHIDCL")
    assert lease.is_road_related is False
    assert lease.category == "other"
    assert lease.subcategories == []

    records = classify_tender(
        "Request for Proposal (RFP) for Selection of Agency for Physical Records Management"
    )
    assert records.is_road_related is False
    assert records.category == "other"


def test_build_text_for_ai_includes_core_fields():
    text = build_text_for_ai(
        title="Construction of 4 lane Highway",
        organization="NHIDCL",
        source="nhidcl",
        portal_tender_id="2026_NHIDC_921000_1",
        state="Assam",
        city=None,
        category="road_construction",
        subcategories=["highway-construction"],
        closing_at_dt=datetime(2026, 12, 16, 9, 30, tzinfo=UTC),
        documents=[
            TenderDocument(
                kind=DocumentKind.NIT,
                label="NIT",
                url="https://nhidcl.com/sites/default/files/nit.pdf",
            )
        ],
    )
    assert "2026_NHIDC_921000_1" in text
    assert "Assam, India" in text
    assert "16-12-2026 15:00 IST" in text
    assert "NIT (nit)" in text
