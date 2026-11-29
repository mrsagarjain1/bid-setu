"""Rupee and date formatting, document kind inference and corrigendum numbering."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from bid_setu.domain.documents import (
    SKIPPED_KINDS,
    display_labels,
    infer_document_kind,
    make_document_id,
    parse_corrigendum_number,
)
from bid_setu.domain.formatting import (
    days_until,
    format_amount_short,
    format_crore,
    format_ist,
    format_ist_short,
    format_rupees,
    indian_grouping,
)
from bid_setu.domain.models import IST, DocumentKind

# ----------------------------------------------------------------------------- formatting


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (0, "0"),
        (999, "999"),
        (1000, "1,000"),
        (424800, "4,24,800"),
        (356751000, "35,67,51,000"),
        (35675100000, "35,67,51,00,000"),
        (-1234567, "-12,34,567"),
    ],
)
def test_indian_grouping(value, expected):
    assert indian_grouping(value) == expected


def test_rupee_and_crore_formats_match_the_gold_tender_amounts():
    assert format_rupees(356751000) == "₹35,67,51,000"
    assert format_crore(35675100000) == "₹3,567.51 crore"
    assert format_amount_short(35675100000) == "₹3,567.51 cr"
    assert format_amount_short(8813000) == "₹88.13 lakh"
    assert format_amount_short(424800) == "₹4.25 lakh"
    assert format_amount_short(4200) == "₹4,200"
    assert format_crore(356751000) == "₹35.68 crore"


def test_ist_formats_show_time_only_when_the_document_gives_one():
    due = datetime(2026, 12, 10, 11, 0, tzinfo=IST)
    assert format_ist(due) == "10 Dec 2026, 11:00 IST"
    assert format_ist(due, has_time=False) == "10 Dec 2026"
    assert format_ist_short(due) == "10 Dec 11:00"
    assert format_ist(None) == "not stated"
    assert format_ist(datetime(2026, 12, 10, 5, 30, tzinfo=UTC)) == "10 Dec 2026, 11:00 IST"


def test_days_until_rounds_up_and_goes_negative_in_the_past():
    now = datetime(2026, 10, 1, 6, 0, tzinfo=UTC)
    assert days_until(datetime(2026, 10, 3, 5, 0, tzinfo=UTC), now) == 2
    assert days_until(datetime(2026, 9, 29, 6, 0, tzinfo=UTC), now) == -2
    assert days_until(None, now) is None


# ----------------------------------------------------------------------------- documents


@pytest.mark.parametrize(
    ("label", "url", "expected"),
    [
        ("Corrigendum No. 2", "https://x/corrigendum_no_2_0.pdf", 2),
        ("Corrigendum-III", "https://x/corriiimjb_0.pdf", 3),
        ("Corrigendum-I", "https://x/corrigendumifhae_0.pdf", 1),
        ("corrigendum-3_1.pdf", "https://x/corrigendum-3_1.pdf", 3),
        ("Corrigendum", "https://x/corrigendumno3_0.pdf", 3),
        ("Corrigendum", "https://x/storage_bid_corrigendum.pdf", None),
        ("Corrigendum", "https://x/corrigendum_issued_on_hiring_of_space.pdf", None),
        ("Notice", "https://x/revised_notice.pdf", None),
        ("Corrigendum-IV", "https://x/a.pdf", 4),
    ],
)
def test_parse_corrigendum_number(label, url, expected):
    assert parse_corrigendum_number(label, url) == expected


def test_infer_document_kind_fixes_files_the_portal_filed_as_rfp():
    portal = DocumentKind.RFP
    assert infer_document_kind(portal, "RFP", "https://x/rfp_36_29.pdf") == DocumentKind.RFP
    assert infer_document_kind(portal, "RFP", "https://x/dca_0.pdf") == DocumentKind.DCA
    assert infer_document_kind(portal, "RFP", "https://x/schedules_0.pdf") == DocumentKind.SCHEDULES
    assert (
        infer_document_kind(portal, "RFP", "https://x/tcs_drawings_0.pdf") == DocumentKind.DRAWINGS
    )
    # a real RFP whose name merely mentions drawings stays an RFP
    assert infer_document_kind(portal, "RFP", "https://x/rfp_with_drawings.pdf") == DocumentKind.RFP
    # a kind the portal set specifically is never changed
    assert infer_document_kind(DocumentKind.NIT, "NIT", "https://x/dca_nit.pdf") == DocumentKind.NIT
    assert (
        infer_document_kind(DocumentKind.OTHER, "x", "https://x/corrigendum_2.pdf")
        == DocumentKind.CORRIGENDUM
    )
    assert DocumentKind.DRAWINGS in SKIPPED_KINDS


def test_display_labels_add_file_names_only_where_labels_repeat():
    items = [
        (DocumentKind.RFP, "RFP", "https://x/rfp_36_29.pdf"),
        (DocumentKind.DCA, "RFP", "https://x/dca_0.pdf"),
        (DocumentKind.NIT, "NIT", "https://x/nit_1.pdf"),
        (DocumentKind.CORRIGENDUM, "Corrigendum", "https://x/a_corrigendum.pdf"),
        (DocumentKind.CORRIGENDUM, "corrigendum", "https://x/b_corrigendum.pdf"),
    ]
    assert display_labels(items) == [
        "RFP (rfp_36_29.pdf)",
        "RFP (dca_0.pdf)",
        "NIT",
        "Corrigendum (a_corrigendum.pdf)",
        "corrigendum (b_corrigendum.pdf)",
    ]


def test_document_ids_are_stable_and_depend_on_tender_and_url():
    one = make_document_id("tnd_a", "https://x/a.pdf")
    assert one == make_document_id("tnd_a", "https://x/a.pdf")
    assert one != make_document_id("tnd_b", "https://x/a.pdf")
    assert one != make_document_id("tnd_a", "https://x/b.pdf")
    assert one.startswith("doc_")
