"""Checks that quoted facts really are on the cited page: quotes, amounts, dates and times."""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal

import pytest

from bid_setu.brief.verify import (
    DocumentText,
    SourceVerifier,
    amount_in_quote,
    dates_in,
    find_quote,
    normalize_text,
    number_in_quote,
    numbers_in,
    times_in,
)
from bid_setu.domain.models import IST, DocumentKind

DATASHEET = """SECTION-7
DATASHEET
(As Mentioned in RFP)
Bidding Schedule ( Refer Clauses 1.1.5, 1.3, 2.11.4(i), 2.12, 2.13 &
3.1.1)
Event Description
Date
Invitation of RFP (NIT)
10.09.2026
Last date for receiving queries
05.10.2026, 1100 Hrs
Pre-BID meeting
05.10.2026, 1500 Hrs
Last date of Request for BID Document
25.10.2026, up to 1100 Hrs
BID Due Date
25.10.2026, up to 1100 Hrs]
Physical Submission of Bid Documents/POA etc.
Upto 11:00 hrs. IST on BID Opening
Date] Only DD, Cheque, ISB etc. for Bid
Security"""

MONEY = """Estimated Cost exclusive of GST (Rs. In Crore) 3567.51
Bid Security (in Rs) 35,67,51,000
RFP document fee Rs. 4,24,800 (non-refundable)
Completion period 60 months. Maintenance period of 120 months. Bid validity 120 days."""


def _pages() -> dict[int, str]:
    return {
        48: "Section 6 general conditions apply to every bidder who submits a bid for this work.",
        49: DATASHEET,
        50: MONEY,
    }


# ----------------------------------------------------------------------------- quotes


def test_normalize_text_ignores_case_punctuation_and_spacing():
    assert normalize_text("BID  Due-Date:\n25.10.2026,") == "bid due date 25 10 2026"


def test_find_quote_exact_on_the_preferred_page():
    match = find_quote("BID Due Date 25.10.2026, up to 1100 Hrs", _pages(), preferred_page=49)
    assert (match.found, match.page, match.exact) == (True, 49, True)


def test_find_quote_survives_line_breaks_and_stray_brackets():
    match = find_quote("Bid Due Date 25.10.2026 up to 1100 Hrs", _pages(), preferred_page=49)
    assert match.found and match.page == 49


def test_find_quote_corrects_the_page_when_the_model_names_a_neighbour():
    match = find_quote("Bid Security (in Rs) 35,67,51,000", _pages(), preferred_page=49)
    assert (match.found, match.page) == (True, 50)


def test_find_quote_searches_the_whole_document_when_the_page_is_far_off():
    match = find_quote("Bid Security (in Rs) 35,67,51,000", _pages(), preferred_page=5)
    assert (match.found, match.page) == (True, 50)


def test_find_quote_across_a_page_break():
    pages = {
        10: "the bidder shall submit the performance security within thirty days of",
        11: "the date of award letter in the form of a bank guarantee",
    }
    match = find_quote(
        "performance security within thirty days of the date of award letter",
        pages,
        preferred_page=10,
    )
    assert (match.found, match.exact, match.page) == (True, True, 10)


def test_find_quote_tolerates_one_ocr_slip_in_a_long_quote():
    page = {
        1: "the last date for submission of bids is extended to 10 12 2026 up to 1100 hours ist"
    }
    quote = "the last date for subm1ssion of bids is extended to 10.12.2026 up to 1100 hours IST"
    match = find_quote(quote, page, preferred_page=1)
    assert match.found and match.exact is False and match.coverage >= 0.9


def test_find_quote_rejects_a_quote_with_several_wrong_words():
    page = {
        1: "the last date for submission of bids is extended to 10 12 2026 up to 1100 hours ist"
    }
    quote = "the final day for receipt of bids is extended to 10.12.2026 up to 1100 hours IST"
    assert find_quote(quote, page, preferred_page=1).found is False


def test_find_quote_rejects_invented_and_too_short_quotes():
    assert (
        find_quote("The bid security is five percent of the estimated cost", _pages()).found
        is False
    )
    assert find_quote("Datasheet", _pages()).found is False
    assert find_quote("", _pages()).found is False
    assert find_quote("some words here", {}).found is False


# ----------------------------------------------------------------------------- amounts and numbers


@pytest.mark.parametrize(
    ("amount", "quote", "expected"),
    [
        (356751000, "Bid Security (in Rs) 35,67,51,000", True),
        (35675100000, "Estimated Cost exclusive of GST (Rs. In Crore) 3567.51", True),
        (424800, "RFP document fee Rs. 4,24,800 (non-refundable)", True),
        (424800, "Fee of Rs 4.248 lakh", True),
        (356751000, "Bid Security (in Rs) 35,67,50,000", False),
        (3567510000, "Estimated Cost (Rs. In Crore) 3567.51", False),
    ],
)
def test_amount_in_quote(amount, quote, expected):
    assert amount_in_quote(amount, quote) is expected


def test_numbers_in_reads_indian_and_decimal_formats():
    assert numbers_in("Rs. 35,67,51,000 and 60 months") == [Decimal("356751000"), Decimal("60")]
    assert numbers_in("Rs. In Crore 3567.51, 0.1 percent") == [Decimal("3567.51"), Decimal("0.1")]


def test_number_in_quote():
    assert number_in_quote(60, "Completion period 60 months.") is True
    assert number_in_quote(120, "Completion period 60 months.") is False
    assert number_in_quote(2.5, "a rate of 2.5 percent") is True


# ----------------------------------------------------------------------------- dates and times


def test_dates_in_reads_the_formats_tender_documents_use():
    text = "05.10.2026, 5-Oct-2026, 10th December 2026, Dec 10, 2026, 2026-10-05, 31.02.2026"
    assert dates_in(text) == {date(2026, 10, 5), date(2026, 12, 10)}


def test_times_in_reads_hours_in_several_styles_without_mistaking_dates():
    assert times_in("25.10.2026, up to 1100 Hrs") == {(11, 0)}
    assert times_in("Upto 11:00 hrs. IST on BID Opening Date") == {(11, 0)}
    assert times_in("at 11.30 hrs on 05.10.2026") == {(11, 30)}
    assert times_in("Pre-BID meeting 3 PM and 10:15 am") == {(15, 0), (10, 15)}
    assert times_in("only the date 25.10.2026") == set()


# ----------------------------------------------------------------------------- source checker


def _verifier() -> SourceVerifier:
    return SourceVerifier(
        [
            DocumentText(
                token="D2",
                doc_id="doc_rfp",
                kind=DocumentKind.RFP,
                label="RFP",
                url="https://x/rfp.pdf",
                pages=_pages(),
                ocr_pages=frozenset({50}),
            )
        ]
    )


def _ist(year, month, day, hour=0, minute=0) -> datetime:
    return datetime(year, month, day, hour, minute, tzinfo=IST)


def test_checker_accepts_a_good_date_and_time_quote():
    source = _verifier().check(
        "D2",
        49,
        "BID Due Date 25.10.2026, up to 1100 Hrs",
        dates=[(_ist(2026, 10, 25, 11, 0), True)],
    )
    assert (source.verified, source.verification, source.page) == (True, "ok", 49)
    assert source.doc_id == "doc_rfp" and source.doc_kind == DocumentKind.RFP
    assert source.from_ocr is False


def test_checker_marks_ocr_pages_and_corrected_pages():
    source = _verifier().check("d2", 49, "Bid Security (in Rs) 35,67,51,000", amount_inr=356751000)
    assert (source.verified, source.verification, source.page) == (True, "ok_page_corrected", 50)
    assert source.from_ocr is True


@pytest.mark.parametrize(
    ("kwargs", "quote", "reason"),
    [
        ({"amount_inr": 356751001}, "Bid Security (in Rs) 35,67,51,000", "amount_not_in_quote"),
        ({"number": 90}, "Completion period 60 months", "number_not_in_quote"),
        (
            {"dates": [(_ist(2026, 10, 26, 11, 0), True)]},
            "BID Due Date 25.10.2026, up to 1100 Hrs",
            "date_not_in_quote",
        ),
        (
            {"dates": [(_ist(2026, 10, 25, 15, 0), True)]},
            "BID Due Date 25.10.2026, up to 1100 Hrs",
            "time_not_in_quote",
        ),
    ],
)
def test_checker_rejects_values_the_quote_does_not_contain(kwargs, quote, reason):
    pages = {**_pages(), 51: "Completion period 60 months"}
    verifier = SourceVerifier([DocumentText("D2", "doc_rfp", DocumentKind.RFP, "RFP", "u", pages)])
    source = verifier.check("D2", 49, quote, **kwargs)
    assert source.verified is False
    assert source.verification == reason


def test_checker_reports_missing_document_empty_quote_and_unfound_quote():
    verifier = _verifier()
    assert verifier.check("D9", 1, "anything here").verification == "unknown_document"
    assert verifier.check("D2", 1, "   ").verification == "empty_quote"
    missing = verifier.check("D2", 49, "The bid security is five percent of the cost")
    assert (missing.verified, missing.verification) == (False, "quote_not_found")


def test_checker_skips_the_time_check_for_a_date_given_without_a_time():
    source = _verifier().check(
        "D2",
        49,
        "Invitation of RFP (NIT) 10.09.2026",
        dates=[(_ist(2026, 9, 10), False)],
    )
    assert source.verified is True
