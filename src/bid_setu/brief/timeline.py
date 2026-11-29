"""Builds the date timeline of a tender from its documents and corrigenda, and finds conflicts.

The model only reads dates out of the documents. Applying corrigenda in order, spotting a
corrigendum that quotes a date the earlier documents do not give, and counting extensions are all
done here in plain code, so the same input always gives the same timeline.
"""

from __future__ import annotations

import re
from datetime import date, datetime, timedelta

from bid_setu.domain.brief import (
    EVENT_LABELS,
    CorrigendumFact,
    DateEvent,
    DateFact,
    FactSource,
    TenderFacts,
    Timeline,
    TimelineChange,
    TimelineConflict,
    TimelineEvent,
)
from bid_setu.domain.formatting import as_ist, format_ist
from bid_setu.domain.models import IST

EVENT_ORDER: tuple[DateEvent, ...] = (
    DateEvent.INVITATION,
    DateEvent.QUERIES_DEADLINE,
    DateEvent.PREBID_MEETING,
    DateEvent.AUTHORITY_REPLY,
    DateEvent.BID_DOC_REQUEST_DEADLINE,
    DateEvent.BID_DUE,
    DateEvent.PHYSICAL_SUBMISSION,
    DateEvent.TECHNICAL_OPENING,
    DateEvent.FINANCIAL_OPENING,
    DateEvent.OTHER,
)

_OPENING_DATE_RULE = re.compile(r"opening\s+date|date\s+of\s+(?:bid\s+)?opening", re.IGNORECASE)
_CLOCK = re.compile(r"(\d{1,2})\s*[:.]\s*(\d{2})\s*(?:hrs?|hours)|(\d{2})(\d{2})\s*(?:hrs?|hours)")


def same_moment(
    first: datetime | None,
    second: datetime | None,
    *,
    first_has_time: bool = True,
    second_has_time: bool = True,
) -> bool:
    """Compare two moments to the minute, or to the day when one of them has no time."""
    if first is None or second is None:
        return first is second
    a, b = as_ist(first), as_ist(second)
    if not (first_has_time and second_has_time):
        return a.date() == b.date()
    return a.replace(second=0, microsecond=0) == b.replace(second=0, microsecond=0)


def _pick_baseline(facts: TenderFacts) -> tuple[dict[DateEvent, DateFact], list[TimelineConflict]]:
    """One baseline fact per event; the original documents may disagree, which is reported."""
    chosen: dict[DateEvent, DateFact] = {}
    conflicts: list[TimelineConflict] = []
    for fact in facts.key_dates:
        if fact.event == DateEvent.OTHER:
            continue
        existing = chosen.get(fact.event)
        if existing is None:
            chosen[fact.event] = fact
            continue
        if existing.at is None and fact.at is not None:
            chosen[fact.event] = fact
            continue
        if (
            existing.at is not None
            and fact.at is not None
            and not same_moment(
                existing.at,
                fact.at,
                first_has_time=existing.has_time,
                second_has_time=fact.has_time,
            )
        ):
            label = EVENT_LABELS[fact.event].lower()
            conflicts.append(
                TimelineConflict(
                    event=fact.event,
                    corrigendum_label="Original documents",
                    quoted_at=fact.at,
                    expected_at=existing.at,
                    message=(
                        f"The original documents give two different dates for the {label}: "
                        f"{format_ist(existing.at, has_time=existing.has_time)} and "
                        f"{format_ist(fact.at, has_time=fact.has_time)}."
                    ),
                    source=fact.source or FactSource(),
                )
            )
    return chosen, conflicts


def order_corrigenda(items: list[CorrigendumFact]) -> list[CorrigendumFact]:
    """Oldest first. Numbered corrigenda go by number, which is how the authority issues them.

    A corrigendum without a number is slotted in by its issue date (before the first numbered one
    issued after it), and one with neither goes last, keeping the order the portal lists it in.
    Sorting by issue date alone is not safe: a letter whose date could not be read would be applied
    last and bring back a date that a later corrigendum had already replaced.
    """
    ordered = sorted(
        (c for c in items if c.number is not None),
        key=lambda c: (c.number, c.issued_on or date.max),
    )
    unnumbered = [c for c in items if c.number is None]
    dated = sorted((c for c in unnumbered if c.issued_on is not None), key=lambda c: c.issued_on)
    for item in dated:
        position = next(
            (
                i
                for i, other in enumerate(ordered)
                if other.issued_on is not None and other.issued_on > item.issued_on
            ),
            len(ordered),
        )
        ordered.insert(position, item)
    ordered.extend(c for c in unnumbered if c.issued_on is None)
    return ordered


def _rule_time(note: str | None) -> tuple[int, int] | None:
    if not note:
        return None
    match = _CLOCK.search(note)
    if not match:
        return None
    if match.group(1) is not None:
        return int(match.group(1)), int(match.group(2))
    return int(match.group(3)), int(match.group(4))


def _derive_physical_submission(events: dict[DateEvent, TimelineEvent]) -> None:
    """Documents often say physical papers are due 'on the bid opening date'. Derive that date."""
    physical = events.get(DateEvent.PHYSICAL_SUBMISSION)
    opening = events.get(DateEvent.TECHNICAL_OPENING)
    if physical is None or opening is None or physical.changes:
        return
    if physical.original_at is not None or not physical.note:
        return
    if not _OPENING_DATE_RULE.search(physical.note):
        return
    clock = _rule_time(physical.note)

    def on_opening(moment: datetime | None) -> datetime | None:
        if moment is None:
            return None
        local = as_ist(moment)
        hour, minute = clock if clock else (local.hour, local.minute)
        return local.replace(hour=hour, minute=minute, second=0, microsecond=0)

    physical.original_at = on_opening(opening.original_at)
    physical.current_at = on_opening(opening.current_at)
    physical.has_time = True
    physical.derived = True


def build_timeline(facts: TenderFacts, corrigenda: list[CorrigendumFact]) -> Timeline:
    """Apply corrigenda in date order to the dates of the NIT and RFP."""
    baseline, conflicts = _pick_baseline(facts)
    events: dict[DateEvent, TimelineEvent] = {}
    for event, fact in baseline.items():
        events[event] = TimelineEvent(
            event=event,
            label=fact.label or EVENT_LABELS[event],
            original_at=fact.at,
            current_at=fact.at,
            has_time=fact.has_time,
            note=fact.note,
            source=fact.source,
        )

    for corrigendum in order_corrigenda(corrigenda):
        for change in corrigendum.changes:
            if change.field == DateEvent.OTHER or change.new_at is None:
                continue
            label = (
                f"Corrigendum {corrigendum.number}" if corrigendum.number else corrigendum.doc_label
            )
            target = events.get(change.field)
            if target is None:
                target = TimelineEvent(
                    event=change.field,
                    label=change.label or EVENT_LABELS[change.field],
                    original_at=change.old_at,
                    current_at=change.old_at,
                    has_time=change.has_time,
                )
                events[change.field] = target
            elif (
                change.old_at is not None
                and target.current_at is not None
                and not same_moment(
                    change.old_at,
                    target.current_at,
                    first_has_time=change.has_time,
                    second_has_time=target.has_time,
                )
            ):
                conflicts.append(
                    TimelineConflict(
                        event=change.field,
                        corrigendum_no=corrigendum.number,
                        corrigendum_label=label,
                        quoted_at=change.old_at,
                        expected_at=target.current_at,
                        message=(
                            f"{label} gives the current {EVENT_LABELS[change.field].lower()} as "
                            f"{format_ist(change.old_at, has_time=change.has_time)}, but the "
                            f"earlier documents give "
                            f"{format_ist(target.current_at, has_time=target.has_time)}."
                        ),
                        source=change.source,
                    )
                )
            target.changes.append(
                TimelineChange(
                    corrigendum_no=corrigendum.number,
                    corrigendum_label=label,
                    issued_on=corrigendum.issued_on,
                    old_at=change.old_at,
                    new_at=change.new_at,
                    source=change.source,
                )
            )
            target.current_at = change.new_at
            target.has_time = change.has_time

    _derive_physical_submission(events)

    ordered = sorted(
        events.values(),
        key=lambda item: (
            EVENT_ORDER.index(item.event) if item.event in EVENT_ORDER else len(EVENT_ORDER),
        ),
    )

    extensions = 0
    extended_days: int | None = None
    bid_due = events.get(DateEvent.BID_DUE)
    if bid_due is not None and bid_due.changes:
        extensions = len(bid_due.changes)
        if bid_due.original_at is not None and bid_due.current_at is not None:
            delta: timedelta = (
                as_ist(bid_due.current_at).date() - as_ist(bid_due.original_at).date()
            )
            extended_days = delta.days
    return Timeline(
        events=ordered,
        conflicts=conflicts,
        bid_due_extensions=extensions,
        bid_due_extended_days=extended_days,
    )


def local_date(value: datetime) -> date:
    return value.astimezone(IST).date()
