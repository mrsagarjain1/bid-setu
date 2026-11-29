"""Builds an iCalendar (.ics) file of a tender's deadlines for Google, Outlook or Apple Calendar."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from bid_setu.domain.brief import EVENT_LABELS, DateEvent, Timeline, TimelineEvent
from bid_setu.domain.formatting import as_ist, format_ist
from bid_setu.domain.models import Tender

CRLF = "\r\n"
PRODID = "-//bid-setu//Tender deadlines//EN"
MEETING_LENGTH = timedelta(hours=1)

CALENDAR_EVENTS: tuple[DateEvent, ...] = (
    DateEvent.QUERIES_DEADLINE,
    DateEvent.PREBID_MEETING,
    DateEvent.AUTHORITY_REPLY,
    DateEvent.BID_DOC_REQUEST_DEADLINE,
    DateEvent.BID_DUE,
    DateEvent.PHYSICAL_SUBMISSION,
    DateEvent.TECHNICAL_OPENING,
    DateEvent.FINANCIAL_OPENING,
)

_ALARMS: dict[DateEvent, tuple[str, ...]] = {
    DateEvent.BID_DUE: ("-P2D", "-PT3H"),
    DateEvent.PHYSICAL_SUBMISSION: ("-P1D",),
    DateEvent.PREBID_MEETING: ("-P1D", "-PT1H"),
    DateEvent.QUERIES_DEADLINE: ("-P1D",),
    DateEvent.BID_DOC_REQUEST_DEADLINE: ("-P1D",),
}


@dataclass(frozen=True)
class CalendarEntry:
    uid: str
    summary: str
    description: str
    start: datetime
    all_day: bool
    sequence: int = 0
    end: datetime | None = None
    url: str | None = None
    alarms: tuple[str, ...] = field(default_factory=tuple)


def escape_text(value: str) -> str:
    """Escape a text value as RFC 5545 requires (backslash, semicolon, comma, line breaks)."""
    return (
        value.replace("\\", "\\\\")
        .replace(";", "\\;")
        .replace(",", "\\,")
        .replace("\r\n", "\\n")
        .replace("\n", "\\n")
        .replace("\r", "\\n")
    )


def fold_line(line: str) -> str:
    """Fold a content line at 75 octets, never inside a multibyte character."""
    encoded = line.encode("utf-8")
    if len(encoded) <= 75:
        return line
    parts: list[str] = []
    current = ""
    current_bytes = 0
    limit = 75
    for char in line:
        size = len(char.encode("utf-8"))
        if current_bytes + size > limit:
            parts.append(current)
            current, current_bytes = "", 0
            limit = 74  # continuation lines start with one space
        current += char
        current_bytes += size
    parts.append(current)
    return (CRLF + " ").join(parts)


def _utc(value: datetime) -> str:
    return value.astimezone(UTC).strftime("%Y%m%dT%H%M%SZ")


def _short_title(tender: Tender, name: str | None) -> str:
    title = " ".join((name or tender.title).split())
    return title if len(title) <= 90 else title[:87].rstrip() + "..."


def _describe(tender: Tender, event: TimelineEvent, title: str) -> str:
    lines = [title]
    if tender.portal_tender_id:
        lines.append(f"Tender ID: {tender.portal_tender_id}")
    if event.changes:
        lines.append(
            f"Changed {len(event.changes)} time(s). Original date: "
            f"{format_ist(event.original_at, has_time=event.has_time)}."
        )
        lines.append(f"Latest change: {event.changes[-1].corrigendum_label}.")
    if event.derived:
        lines.append("Worked out from the rule 'on the bid opening date' in the documents.")
    if event.note and event.current_at is None:
        lines.append(event.note)
    lines.append(f"Official tender page: {tender.source_url}")
    lines.append("Check the portal before you rely on this date.")
    return "\n".join(lines)


def build_entries(
    tender: Tender, timeline: Timeline, *, name: str | None = None
) -> list[CalendarEntry]:
    """One calendar entry for each deadline or meeting that has a date."""
    title = _short_title(tender, name)
    entries: list[CalendarEntry] = []
    for event_name in CALENDAR_EVENTS:
        event = timeline.get(event_name)
        if event is None or event.current_at is None:
            continue
        label = EVENT_LABELS.get(event_name, event.label)
        start = as_ist(event.current_at)
        all_day = not event.has_time
        end = (
            start + MEETING_LENGTH
            if event_name == DateEvent.PREBID_MEETING and not all_day
            else None
        )
        entries.append(
            CalendarEntry(
                uid=f"{tender.id}-{event_name.value}@bid-setu",
                summary=f"{label}: {title}",
                description=_describe(tender, event, title),
                start=start,
                all_day=all_day,
                sequence=len(event.changes),
                end=end,
                url=tender.source_url,
                alarms=_ALARMS.get(event_name, ()),
            )
        )
    return entries


def render_ics(
    entries: list[CalendarEntry],
    *,
    calendar_name: str,
    stamp: datetime | None = None,
) -> str:
    """The text of the .ics file."""
    now = _utc(stamp or datetime.now(UTC))
    lines: list[str] = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        f"PRODID:{PRODID}",
        "CALSCALE:GREGORIAN",
        "METHOD:PUBLISH",
        f"X-WR-CALNAME:{escape_text(calendar_name)}",
        "X-WR-TIMEZONE:Asia/Kolkata",
    ]
    for entry in entries:
        lines.extend(["BEGIN:VEVENT", f"UID:{entry.uid}", f"DTSTAMP:{now}"])
        if entry.all_day:
            lines.append(f"DTSTART;VALUE=DATE:{entry.start:%Y%m%d}")
        else:
            lines.append(f"DTSTART:{_utc(entry.start)}")
            if entry.end is not None:
                lines.append(f"DTEND:{_utc(entry.end)}")
        lines.append(f"SEQUENCE:{entry.sequence}")
        lines.append(f"SUMMARY:{escape_text(entry.summary)}")
        lines.append(f"DESCRIPTION:{escape_text(entry.description)}")
        if entry.url:
            lines.append(f"URL:{entry.url}")
        lines.append("TRANSP:TRANSPARENT")
        for trigger in entry.alarms:
            lines.extend(
                [
                    "BEGIN:VALARM",
                    "ACTION:DISPLAY",
                    f"DESCRIPTION:{escape_text(entry.summary)}",
                    f"TRIGGER:{trigger}",
                    "END:VALARM",
                ]
            )
        lines.append("END:VEVENT")
    lines.append("END:VCALENDAR")
    return CRLF.join(fold_line(line) for line in lines) + CRLF
