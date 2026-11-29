"""The deadline calendar (.ics): structure, escaping, folding and stable updates."""

from __future__ import annotations

from datetime import UTC, datetime

from bid_setu.brief.calendar import (
    CRLF,
    build_entries,
    escape_text,
    fold_line,
    render_ics,
)
from bid_setu.brief.timeline import build_timeline
from bid_setu.domain.brief import DateEvent, TenderFacts
from fakes import make_tender
from gold import gold_corrigenda, gold_key_dates, ist

STAMP = datetime(2026, 11, 20, 4, 0, tzinfo=UTC)


def _ics(name: str | None = "Singhpora-Vailoo twin tube tunnel") -> tuple[str, list]:
    tender = make_tender()
    timeline = build_timeline(TenderFacts(key_dates=gold_key_dates()), gold_corrigenda())
    entries = build_entries(tender, timeline, name=name)
    return render_ics(entries, calendar_name="Tender deadlines", stamp=STAMP), entries


def _unfold(text: str) -> list[str]:
    return text.replace(CRLF + " ", "").split(CRLF)


def test_calendar_is_a_valid_iCalendar_envelope_with_crlf_line_ends():
    text, _ = _ics()
    assert text.startswith("BEGIN:VCALENDAR\r\nVERSION:2.0\r\n")
    assert text.endswith("END:VCALENDAR\r\n")
    assert "\n" not in text.replace("\r\n", "")
    # queries, pre-bid, reply, bid-document request, bid due, physical submission, opening
    assert text.count("BEGIN:VEVENT") == 7
    assert text.count("END:VEVENT") == 7
    assert text.count("BEGIN:VALARM") == text.count("END:VALARM") > 0


def test_physical_lines_never_exceed_75_octets():
    text, _ = _ics("A very long tunnel name, with commas; semicolons and café ₹ " * 6)
    for line in text.split(CRLF):
        assert len(line.encode("utf-8")) <= 75


def test_unfolding_restores_the_original_lines_even_with_multibyte_text():
    long_line = "SUMMARY:" + "₹अ" * 60
    folded = fold_line(long_line)
    assert folded.replace(CRLF + " ", "") == long_line
    assert all(len(part.encode("utf-8")) <= 75 for part in folded.split(CRLF))


def test_the_bid_due_event_holds_the_latest_date_and_the_change_count():
    text, entries = _ics()
    lines = _unfold(text)
    due = next(e for e in entries if e.uid.endswith("bid_due@bid-setu"))
    assert due.start == ist(12, 10, 11)
    assert due.sequence == 3
    # 10 Dec 2026 11:00 IST is 05:30 UTC
    assert "DTSTART:20261210T053000Z" in lines
    assert "SEQUENCE:3" in lines
    summary = next(line for line in lines if line.startswith("SUMMARY:Bid due"))
    assert "Singhpora-Vailoo twin tube tunnel" in summary


def test_uids_are_stable_so_calendar_apps_update_instead_of_duplicating():
    first = _ics()[1]
    second = _ics()[1]
    assert [e.uid for e in first] == [e.uid for e in second]
    assert len({e.uid for e in first}) == len(first)
    assert all(e.uid.startswith(make_tender().id) for e in first)


def test_date_only_events_become_all_day_events():
    text, entries = _ics()
    reply = next(e for e in entries if e.uid.endswith("authority_reply@bid-setu"))
    assert reply.all_day is True
    assert "DTSTART;VALUE=DATE:20261021" in _unfold(text)


def test_the_prebid_meeting_lasts_an_hour_and_deadlines_have_no_end():
    _, entries = _ics()
    meeting = next(e for e in entries if e.uid.endswith("prebid_meeting@bid-setu"))
    due = next(e for e in entries if e.uid.endswith("bid_due@bid-setu"))
    assert meeting.end is not None and (meeting.end - meeting.start).total_seconds() == 3600
    assert due.end is None


def test_bid_due_has_two_reminders_and_the_description_names_the_original_date():
    text, entries = _ics()
    lines = _unfold(text)
    due = next(e for e in entries if e.uid.endswith("bid_due@bid-setu"))
    assert due.alarms == ("-P2D", "-PT3H")
    assert "TRIGGER:-P2D" in lines and "TRIGGER:-PT3H" in lines
    start = lines.index(f"UID:{due.uid}")
    block = lines[start : lines.index("END:VEVENT", start)]
    description = next(line for line in block if line.startswith("DESCRIPTION:Singhpora"))
    assert "Changed 3 time(s)" in description
    assert "25 Oct 2026\\, 11:00 IST" in description  # commas are escaped in iCalendar text
    assert "Latest change: Corrigendum 4." in description


def test_text_values_are_escaped():
    assert escape_text("a, b; c\\d\nnext") == "a\\, b\\; c\\\\d\\nnext"


def test_events_without_a_date_are_left_out():
    tender = make_tender()
    only_note = TenderFacts(
        key_dates=[k for k in gold_key_dates() if k.event == DateEvent.PHYSICAL_SUBMISSION]
    )
    timeline = build_timeline(only_note, [])
    assert build_entries(tender, timeline) == []
