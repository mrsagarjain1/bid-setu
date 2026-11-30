"""A corrigendum table keeps the old and the new date in separate blocks of the page text.

Real case, Corrigendum-II of 2026_NHIDC_921000_1: the PDF text lists the "Existing Clause" lines,
then other text, then the "Proposed Clause" lines. One quote cannot hold both dates, so the new
date and the old date each get a quote of their own.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from bid_setu.brief.facts import build_corrigenda
from bid_setu.brief.schemas import RawCorrigenda
from bid_setu.brief.verify import DocumentText, SourceVerifier
from bid_setu.domain.models import IST, DocumentKind
from bid_setu.llm.prompts import CORRIGENDA_SYSTEM

# The text of the real page, in the order the PDF reader gave it.
TABLE_PAGE = """\
National Highways & Infrastructure Development Corporation Limited
Subject: Construction of 4 Lane Highway from Baihata Chariali (Ch. 0+000), near Guwahati to Tezpur
(Ch. 150+971) excluding Mangaldoi Bypass along NH-15 in the State of Assam on BOT Toll Mode.
Clause no. / Ref.
NIT,
CI. 1.3, Section-1,
Corrigendum-ll
CI. 2.12 & 2.14.2.3
of Section-2 of RFP
Please find herewith, Corrigendum-l pertaining to the modification in tender details are as
Existing Clause
Bid Due Date: 21.10.2026 (1500 Hrs.)
Azadi ka
Amrit Mahotsav
Bid Opening Date: 22.10.2026 (1500 Hrs.)
CN 44YO 20t4GC2e)
(A Government of India Enterprise)
Date: 15.10.2026
Proposed Clause
Bid Due Date: 30.11.2026 (1500 Hrs.)
Bid Opening Date: 01.12.2026 (1500 Hrs.)
(Saurav Deo)
Dy. General Manager (Tech.)
Assam-I/ NHIDCL-HQ"""

SENTENCE_PAGE = (
    "The Bid Due Date is extended from 21.10.2026 (1500 Hrs.) to 30.11.2026 (1500 Hrs.)."
)

NEW_LINE = "Bid Due Date: 30.11.2026 (1500 Hrs.)"
OLD_LINE = "Bid Due Date: 21.10.2026 (1500 Hrs.)"


def _verifier() -> SourceVerifier:
    return SourceVerifier(
        [
            DocumentText(
                token="D3",
                doc_id="doc_c2",
                kind=DocumentKind.CORRIGENDUM,
                label="Corrigendum-II",
                url="https://x/c2.pdf",
                pages={1: TABLE_PAGE, 2: SENTENCE_PAGE},
            )
        ]
    )


def _src(quote: str, page: int = 1) -> dict[str, Any]:
    return {"doc": "D3", "page": page, "quote": quote}


def _change(**overrides: Any) -> dict[str, Any]:
    change: dict[str, Any] = {
        "field": "bid_due",
        "label": "Bid Due Date",
        "old_at": "2026-10-21T15:00",
        "new_at": "2026-11-30T15:00",
        "summary": "The bid due date is extended.",
        "source": _src(NEW_LINE),
        "old_source": _src(OLD_LINE),
    }
    change.update(overrides)
    return change


def _built(change: dict[str, Any]):
    raw = RawCorrigenda.model_validate(
        {"corrigenda": [{"doc": "D3", "number": 2, "issued_on": "2026-10-15", "changes": [change]}]}
    )
    [corrigendum] = build_corrigenda(raw, _verifier())
    [built] = corrigendum.changes
    return built


def _ist(month: int, day: int, hour: int = 0, minute: int = 0) -> datetime:
    return datetime(2026, month, day, hour, minute, tzinfo=IST)


def test_each_date_of_a_table_change_passes_with_a_quote_of_its_own():
    change = _built(_change())
    assert change.source.verified is True and change.source.verification == "ok"
    assert change.source.quote == NEW_LINE
    assert change.new_at == _ist(11, 30, 15)
    assert change.old_at == _ist(10, 21, 15)


def test_a_quote_that_joins_the_two_blocks_is_still_not_accepted():
    # What the model returned before: both lines in one quote, with the page text between them
    # left out. The check is not loosened for it.
    change = _built(_change(source=_src(f"{OLD_LINE} {NEW_LINE}"), old_source=None))
    assert change.source.verified is False
    assert change.source.verification == "quote_not_found"


def test_an_old_date_with_no_quote_is_dropped_and_the_new_date_stays():
    change = _built(_change(old_source=None))
    assert change.source.verified is True
    assert change.new_at == _ist(11, 30, 15)
    assert change.old_at is None


def test_an_old_date_whose_quote_is_not_on_the_page_is_dropped():
    change = _built(_change(old_source=_src("The due date before this letter was 21.10.2026")))
    assert change.source.verified is True
    assert change.old_at is None


def test_an_old_date_that_its_quote_does_not_contain_is_dropped():
    # The line is on the page, but it states the opening date, not the 21 October due date.
    change = _built(_change(old_source=_src("Bid Opening Date: 22.10.2026 (1500 Hrs.)")))
    assert change.source.verified is True
    assert change.old_at is None


def test_an_old_time_that_its_quote_does_not_contain_is_dropped():
    change = _built(_change(old_at="2026-10-21T11:00"))
    assert change.source.verified is True
    assert change.old_at is None


def test_one_sentence_that_states_both_dates_still_checks_both():
    change = _built(_change(source=_src(SENTENCE_PAGE, page=2), old_source=None))
    assert change.source.verified is True
    assert change.new_at == _ist(11, 30, 15)
    assert change.old_at == _ist(10, 21, 15)


def test_an_empty_old_source_falls_back_to_the_quote_of_the_change():
    change = _built(
        _change(
            source=_src(SENTENCE_PAGE, page=2),
            old_source={"doc": "D3", "page": 2, "quote": "   "},
        )
    )
    assert change.old_at == _ist(10, 21, 15)


def test_a_wrong_new_date_is_still_rejected_whatever_the_old_quote_says():
    change = _built(_change(new_at="2026-12-15T15:00"))
    assert change.source.verified is False
    assert change.source.verification == "date_not_in_quote"


def test_a_change_with_only_an_old_date_is_checked_against_that_date_as_before():
    change = _built(_change(new_at=None, source=_src(OLD_LINE), old_source=None))
    assert change.source.verified is True
    assert change.old_at == _ist(10, 21, 15) and change.new_at is None


def test_the_prompt_asks_for_the_old_date_quote_the_schema_reads():
    assert "old_source" in CORRIGENDA_SYSTEM
