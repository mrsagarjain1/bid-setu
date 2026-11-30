"""Corrigendum timeline of the gold tender, plus the five-line and one-page rendering."""

from __future__ import annotations

import random
from datetime import UTC, datetime

from bid_setu.brief.render import (
    build_search_text,
    describe_amount,
    extension_text,
    render_corrigenda,
    render_five_line,
    render_one_page,
    trusted_corrigenda,
    trusted_facts,
)
from bid_setu.brief.timeline import build_timeline, order_corrigenda, same_moment
from bid_setu.brief.watchouts import (
    DocumentCoverage,
    add_portal_dates,
    build_watch_outs,
    portal_timeline,
)
from bid_setu.domain.brief import CorrigendumFact, CorrigendumNote, DateEvent, TenderFacts
from fakes import make_tender
from gold import change, gold_corrigenda, gold_facts, gold_key_dates, ist, key_date, source


def _timeline():
    return build_timeline(TenderFacts(key_dates=gold_key_dates()), gold_corrigenda())


# ----------------------------------------------------------------------------- timeline


def test_bid_due_moves_three_times_and_46_days():
    timeline = _timeline()
    due = timeline.get(DateEvent.BID_DUE)
    assert due.original_at == ist(10, 25, 11)
    assert due.current_at == ist(12, 10, 11)
    assert [c.corrigendum_no for c in due.changes] == [2, 3, 4]
    assert due.changed is True
    assert timeline.bid_due_extensions == 3
    assert timeline.bid_due_extended_days == 46


def test_every_event_ends_on_its_latest_corrigendum_date():
    timeline = _timeline()
    current = {e.event: e.current_at for e in timeline.events}
    assert current[DateEvent.QUERIES_DEADLINE] == ist(10, 15, 11)
    assert current[DateEvent.PREBID_MEETING] == ist(10, 15, 15)
    assert current[DateEvent.AUTHORITY_REPLY] == ist(10, 21)
    assert current[DateEvent.BID_DOC_REQUEST_DEADLINE] == ist(11, 10, 11)
    assert current[DateEvent.TECHNICAL_OPENING] == ist(12, 11, 11)
    assert current[DateEvent.INVITATION] == ist(9, 10)


def test_corrigendum_two_conflicts_with_the_earlier_documents():
    timeline = _timeline()
    assert len(timeline.conflicts) == 3
    assert {c.corrigendum_no for c in timeline.conflicts} == {2}
    by_event = {c.event: c for c in timeline.conflicts}
    due = by_event[DateEvent.BID_DUE]
    assert due.quoted_at == ist(10, 26, 11)
    assert due.expected_at == ist(10, 25, 11)
    assert "Corrigendum 2" in due.message and "25 Oct 2026, 11:00 IST" in due.message
    assert set(by_event) == {
        DateEvent.BID_DUE,
        DateEvent.BID_DOC_REQUEST_DEADLINE,
        DateEvent.TECHNICAL_OPENING,
    }


def test_physical_submission_date_follows_the_opening_date():
    physical = _timeline().get(DateEvent.PHYSICAL_SUBMISSION)
    assert physical.derived is True
    assert physical.original_at == ist(10, 26, 11)
    assert physical.current_at == ist(12, 11, 11)
    assert physical.has_time is True


def test_order_of_input_does_not_change_the_result():
    expected = _timeline()
    corrigenda = gold_corrigenda()
    random.Random(7).shuffle(corrigenda)
    shuffled = build_timeline(TenderFacts(key_dates=gold_key_dates()), corrigenda)
    assert shuffled.model_dump() == expected.model_dump()


def test_events_come_out_in_the_order_things_happen():
    names = [e.event for e in _timeline().events]
    assert names.index(DateEvent.QUERIES_DEADLINE) < names.index(DateEvent.BID_DUE)
    assert names.index(DateEvent.BID_DUE) < names.index(DateEvent.TECHNICAL_OPENING)
    assert names[0] == DateEvent.INVITATION


def test_a_date_only_old_value_matches_a_dated_baseline_without_a_conflict():
    facts = TenderFacts(
        key_dates=[key_date(DateEvent.AUTHORITY_REPLY, ist(10, 12), has_time=False)]
    )
    corrigendum = CorrigendumFact(
        doc_id="d",
        doc_label="C",
        number=1,
        changes=[change(DateEvent.AUTHORITY_REPLY, ist(10, 12, 15), ist(10, 21), has_time=False)],
    )
    timeline = build_timeline(facts, [corrigendum])
    assert timeline.conflicts == []


def test_a_change_to_an_event_the_nit_never_listed_still_gets_a_row():
    corrigendum = CorrigendumFact(
        doc_id="d",
        doc_label="C",
        number=1,
        changes=[change(DateEvent.BID_DUE, ist(10, 25, 11), ist(11, 5, 11))],
    )
    timeline = build_timeline(TenderFacts(), [corrigendum])
    due = timeline.get(DateEvent.BID_DUE)
    assert due.current_at == ist(11, 5, 11) and due.original_at == ist(10, 25, 11)
    assert timeline.bid_due_extensions == 1


def _numbered(number, new_due, *, issued=None):
    return CorrigendumFact(
        doc_id=f"d{number}",
        doc_label=f"Corrigendum {number}",
        number=number,
        issued_on=issued,
        changes=[change(DateEvent.BID_DUE, None, new_due)],
    )


def test_a_corrigendum_whose_date_could_not_be_read_does_not_override_a_later_one():
    # Real case: Corrigendum I carried no readable issue date. Sorting by date put it last, and
    # its older bid due date replaced the newer ones from II and III.
    facts = TenderFacts(key_dates=[key_date(DateEvent.BID_DUE, ist(10, 29, 15))])
    first = _numbered(1, ist(11, 12, 15))
    second = _numbered(2, ist(11, 26, 15), issued=datetime(2026, 11, 10).date())
    third = _numbered(3, ist(12, 17, 15), issued=datetime(2026, 11, 25).date())
    for order in ([first, second, third], [third, first, second], [second, third, first]):
        timeline = build_timeline(facts, order)
        due = timeline.get(DateEvent.BID_DUE)
        assert due.current_at == ist(12, 17, 15)
        assert [c.corrigendum_no for c in due.changes] == [1, 2, 3]
        assert timeline.bid_due_extensions == 3


def test_unnumbered_corrigenda_fall_in_by_issue_date_and_the_rest_come_last():
    numbered_one = _numbered(1, ist(11, 1), issued=datetime(2026, 10, 1).date())
    numbered_two = _numbered(2, ist(11, 20), issued=datetime(2026, 11, 10).date())
    notice = CorrigendumFact(
        doc_id="n",
        doc_label="Notice",
        issued_on=datetime(2026, 11, 5).date(),
        changes=[change(DateEvent.BID_DUE, None, ist(11, 10))],
    )
    undated = CorrigendumFact(
        doc_id="u",
        doc_label="Utility",
        changes=[change(DateEvent.BID_DUE, None, ist(12, 30))],
    )
    ordered = order_corrigenda([undated, numbered_two, notice, numbered_one])
    assert [c.doc_label for c in ordered] == ["Corrigendum 1", "Notice", "Corrigendum 2", "Utility"]


def test_changes_without_a_new_date_or_for_other_fields_are_ignored():
    odd = change(DateEvent.OTHER, None, ist(11, 5, 11))
    corrigendum = CorrigendumFact(doc_id="d", doc_label="C", number=1, changes=[odd])
    assert (
        build_timeline(TenderFacts(key_dates=gold_key_dates()), [corrigendum]).bid_due_extensions
        == 0
    )


def test_two_different_baseline_dates_for_one_event_are_reported():
    facts = TenderFacts(
        key_dates=[
            key_date(DateEvent.BID_DUE, ist(10, 25, 11)),
            key_date(DateEvent.BID_DUE, ist(10, 26, 11)),
        ]
    )
    timeline = build_timeline(facts, [])
    assert len(timeline.conflicts) == 1
    assert "two different dates" in timeline.conflicts[0].message


def test_same_moment_compares_minutes_or_days():
    assert same_moment(ist(10, 25, 11), ist(10, 25, 11, 0)) is True
    assert same_moment(ist(10, 25, 11), ist(10, 25, 12)) is False
    assert same_moment(ist(10, 25), ist(10, 25, 15), first_has_time=False) is True
    assert same_moment(None, None) is True
    assert same_moment(None, ist(10, 25)) is False


# ----------------------------------------------------------------------------- rendering


def test_describe_amount_gives_crore_and_full_rupees():
    assert describe_amount(35_675_100_000) == "₹3,567.51 cr (₹35,67,51,00,000)"
    assert describe_amount(4200) == "₹4,200"


def test_extension_text():
    assert extension_text(_timeline()) == "extended 3 times, 46 days later in all"
    assert extension_text(build_timeline(TenderFacts(), [])) == ""


def test_five_line_brief_of_the_gold_tender():
    tender = make_tender()
    text = render_five_line(tender, gold_facts(), _timeline())
    lines = text.split("\n")
    assert len(lines) == 5
    assert lines[0] == "Singhpora-Vailoo twin tube tunnel on NH-244 (EPC)"
    assert lines[1] == "Cost ₹3,567.51 cr | Bid security ₹35.68 cr | RFP fee ₹4.25 lakh"
    assert lines[2].startswith("Complete in 60 months, then 120 months of maintenance")
    assert "10 Dec 2026, 11:00 IST" in lines[3]
    assert "extended 3 times, 46 days later in all" in lines[3]
    assert "pre-bid meeting 15 Oct 2026, 15:00 IST" in lines[3]
    assert lines[4] == "Eligibility: Technical capacity ₹1,000 cr; Net worth; Joint venture"


def test_the_eligibility_line_leads_with_capacity_rules_and_shows_their_amounts():
    from bid_setu.brief.render import eligibility_highlights
    from bid_setu.domain.brief import EligibilityItem

    def item(kind, title, amount=None):
        return EligibilityItem(kind=kind, title=title, text="x", amount_inr=amount, source=source())

    items = [
        item("other", "Class-III digital signature"),
        item("registration", "Land-border registration"),
        item("joint_venture", "Maximum JV members"),
        item("technical_capacity", "Threshold technical capacity", 10_000_000_000),
        item("financial_capacity", "Minimum net worth", 3_567_500_000),
        item("financial_capacity", "Minimum turnover", 7_135_000_000),
    ]
    assert eligibility_highlights(items) == [
        "Threshold technical capacity ₹1,000 cr",
        "Minimum net worth ₹356.75 cr",
        "Maximum JV members",
    ]
    assert eligibility_highlights([]) == []
    assert eligibility_highlights(items[:1]) == ["Class-III digital signature"]
    line = render_five_line(
        make_tender(), TenderFacts(eligibility=items), build_timeline(TenderFacts(), [])
    )
    assert line.endswith(
        "Eligibility: Threshold technical capacity ₹1,000 cr; Minimum net worth ₹356.75 cr; Maximum JV members"
    )


def test_five_line_asks_the_reader_to_check_the_portal_when_dates_disagree():
    tender = make_tender()
    plain = render_five_line(tender, gold_facts(), _timeline())
    flagged = render_five_line(tender, gold_facts(), _timeline(), check_portal=True)
    assert "Check the portal" not in plain
    assert flagged.split("\n")[3].endswith("Check the portal: the dates disagree")


def test_dates_the_documents_do_not_state_are_taken_from_the_portal_and_labelled():
    tender = make_tender(
        closing_at=datetime(2026, 12, 2, 9, 30, tzinfo=UTC),
        original_closing_at=datetime(2026, 11, 20, 9, 30, tzinfo=UTC),
    )
    timeline = build_timeline(TenderFacts(), [])
    assert timeline.get(DateEvent.BID_DUE) is None
    added = add_portal_dates(timeline, tender)
    assert added == [DateEvent.BID_DUE]
    due = timeline.get(DateEvent.BID_DUE)
    assert due.has_time is False and due.source.verification == "portal"
    assert (timeline.bid_due_extensions, timeline.bid_due_extended_days) == (1, 12)

    # a date the documents do give is never replaced by the portal's
    documented = build_timeline(TenderFacts(key_dates=gold_key_dates()), [])
    before = documented.get(DateEvent.BID_DUE).current_at
    assert add_portal_dates(documented, tender) == []
    assert documented.get(DateEvent.BID_DUE).current_at == before


def test_five_line_brief_falls_back_to_the_title_and_skips_missing_facts():
    tender = make_tender()
    text = render_five_line(tender, TenderFacts(), build_timeline(TenderFacts(), []))
    assert text == tender.title[:157].rstrip() + "..." or text == tender.title
    assert "\n" not in text


def test_one_page_brief_carries_numbers_dates_history_and_citations():
    tender = make_tender()
    facts, timeline = gold_facts(), _timeline()
    watch = build_watch_outs(
        tender=tender,
        all_facts=facts,
        all_corrigenda=gold_corrigenda(),
        timeline=timeline,
        coverage=[],
        facts_verified=40,
        facts_total=40,
    )
    page = render_one_page(tender, facts, timeline, watch)
    assert page.startswith("# Singhpora-Vailoo twin tube tunnel on NH-244")
    assert "| Estimated cost | ₹3,567.51 cr (₹35,67,51,00,000) _(RFP, p.49)_ |" in page
    assert "| Bid security | ₹35.68 cr (₹35,67,51,000)" in page
    assert "## Dates (after corrigenda)" in page
    assert "| Bid Due | 10 Dec 2026, 11:00 IST | Originally 25 Oct 2026, 11:00 IST. " in page
    assert "Corrigendum 2: 10 Nov 2026, 11:00 IST; Corrigendum 3: 25 Nov 2026, 11:00 IST" in page
    assert "(worked out from the opening date)" in page
    assert "## Who can bid" in page and "- **Net worth:**" in page
    assert "Form 1; Form 2" in page and "and 5 more" in page  # 20 forms, 15 shown
    assert "## Watch out" in page and "**Check:**" in page


def test_unverified_facts_never_reach_the_rendered_brief():
    facts = gold_facts()
    facts.estimated_cost.source = source(49, verified=False)
    facts.eligibility[0].source = source(23, verified=False)
    good = trusted_facts(facts)
    assert good.estimated_cost is None and good.bid_security is not None
    assert [e.title for e in good.eligibility] == ["Net worth", "Joint venture"]
    page = render_one_page(make_tender(), good, _timeline(), [])
    assert "Estimated cost" not in page and "Technical capacity" not in page


def test_trusted_corrigenda_drops_unverified_changes():
    corrigenda = gold_corrigenda()
    corrigenda[1].changes[0].source = source(1, "Corrigendum No. 2", verified=False)
    kept = trusted_corrigenda(corrigenda)
    assert len(kept[1].changes) == 2 and len(corrigenda[1].changes) == 3


def test_corrigenda_section_lists_each_change():
    text = render_corrigenda(gold_corrigenda())
    assert "### Corrigendum 4, issued 18 Nov 2026" in text
    assert "- Bid Due: 10 Dec 2026, 11:00 IST (was 25 Nov 2026, 11:00 IST)" in text
    assert render_corrigenda([]) == ""
    assert "Check" not in text  # every quote passed, so nothing is flagged


def test_corrigenda_section_does_not_show_a_change_whose_quote_failed_the_check():
    corrigenda = gold_corrigenda()
    corrigenda[1].changes[0].source = source(1, "Corrigendum No. 2", verified=False)
    text = render_corrigenda(corrigenda)

    # The unchecked date is not shown, but the checked changes of the same corrigendum are.
    assert "- Bid Due: 10 Nov 2026, 11:00 IST" not in text
    assert "- Technical Opening: 11 Nov 2026, 11:00 IST (was 27 Oct 2026, 11:00 IST)" in text
    # The gap is named, with the page to open.
    assert (
        "- **Check:** not shown, because the quote was not found on the page: Bid Due. "
        "Read the corrigendum itself. _(Corrigendum No. 2, p.1)_"
    ) in text
    # Later corrigenda are not touched.
    assert "- Bid Due: 10 Dec 2026, 11:00 IST (was 25 Nov 2026, 11:00 IST)" in text
    assert text.count("**Check:**") == 1


def test_corrigenda_section_counts_notes_that_failed_the_check():
    corrigenda = gold_corrigenda()
    corrigenda[0].notes = [
        CorrigendumNote(summary="Clause 4 is replaced", source=source(2, "Corrigendum No. 1")),
        CorrigendumNote(
            summary="Never checked", source=source(3, "Corrigendum No. 1", verified=False)
        ),
        CorrigendumNote(
            summary="Also never checked", source=source(4, "Corrigendum No. 1", verified=False)
        ),
    ]
    text = render_corrigenda(corrigenda)
    assert "- Clause 4 is replaced _(Corrigendum No. 1, p.2)_" in text
    assert "Never checked" not in text and "Also never checked" not in text
    assert "not found on the page: 2 other changes. Read the corrigendum itself." in text


def test_search_text_holds_the_words_a_bidder_might_search_for():
    text = build_search_text(make_tender(), gold_facts(), gold_corrigenda())
    assert "twin tube tunnel" in text.lower()
    assert "Net worth" in text and "Form 7" in text


# ----------------------------------------------------------------------------- watch outs


def test_watch_outs_flag_conflicts_the_portal_mismatch_and_unread_pages():
    tender = make_tender(closing_at=datetime(2026, 11, 25, 9, 30, tzinfo=UTC))
    facts, corrigenda = gold_facts(), gold_corrigenda()
    corrigenda.append(
        CorrigendumFact(doc_id="d5", doc_label="Utility", unreadable=True, note="Scanned.")
    )
    warnings = build_watch_outs(
        tender=tender,
        all_facts=facts,
        all_corrigenda=corrigenda,
        timeline=build_timeline(TenderFacts(key_dates=gold_key_dates()), corrigenda),
        coverage=[
            DocumentCoverage("Schedules", False, 197, 3, 0),
            DocumentCoverage("RFP", False, 400, 0, 0, shown_pages=300),
        ],
        facts_verified=38,
        facts_total=40,
    )
    codes = [w.code for w in warnings]
    assert codes.count("date_conflict") == 3
    assert "portal_date_differs" in codes and "bid_due_extended" in codes
    assert "corrigendum_unreadable" in codes
    assert "pages_unread" in codes and "document_cut" in codes and "facts_left_out" in codes
    assert warnings[0].severity == "warning"  # warnings come before notes
    left_out = next(w for w in warnings if w.code == "facts_left_out")
    assert "2 of 40 facts" in left_out.message


def test_watch_outs_say_when_no_bid_due_date_could_be_confirmed():
    warnings = build_watch_outs(
        tender=make_tender(),
        all_facts=TenderFacts(),
        all_corrigenda=[],
        timeline=build_timeline(TenderFacts(), []),
        coverage=[],
        facts_verified=0,
        facts_total=0,
    )
    assert [w.code for w in warnings] == ["no_bid_due"]


def test_portal_timeline_uses_day_level_dates_and_notes_a_revision():
    tender = make_tender(
        closing_at=datetime(2026, 12, 10, 9, 30, tzinfo=UTC),
        original_closing_at=datetime(2026, 10, 25, 9, 30, tzinfo=UTC),
    )
    timeline = portal_timeline(tender)
    due = timeline.get(DateEvent.BID_DUE)
    assert due.has_time is False and due.changed is True
    assert timeline.bid_due_extensions == 1 and timeline.bid_due_extended_days == 46
    plain = portal_timeline(make_tender())
    assert plain.get(DateEvent.BID_DUE).changed is False
    assert plain.bid_due_extensions == 0
