"""Warnings shown with a brief: things the reader should check that the facts alone do not say."""

from __future__ import annotations

from dataclasses import dataclass

from bid_setu.brief.facts import iter_sources
from bid_setu.brief.render import extension_text
from bid_setu.brief.timeline import EVENT_ORDER, same_moment
from bid_setu.domain.brief import (
    CorrigendumFact,
    DateEvent,
    FactSource,
    TenderFacts,
    Timeline,
    TimelineChange,
    TimelineEvent,
    WatchOut,
)
from bid_setu.domain.formatting import as_ist, format_ist
from bid_setu.domain.models import Tender


@dataclass(frozen=True)
class DocumentCoverage:
    """How much of one document the brief could read."""

    label: str
    is_corrigendum: bool
    page_count: int
    unread_pages: int
    ocr_pages: int
    shown_pages: int | None = None
    """Pages given to the model when only the first ones were (None when all of them were)."""


def _unverified_names(facts: TenderFacts, corrigenda: list[CorrigendumFact]) -> list[str]:
    names: list[str] = []

    def check(label: str, source: FactSource | None) -> None:
        if source is not None and not source.verified:
            names.append(label)

    for label, fact in (
        ("estimated cost", facts.estimated_cost),
        ("bid security", facts.bid_security),
        ("RFP fee", facts.document_fee),
        ("completion period", facts.completion_months),
        ("maintenance period", facts.maintenance_months),
        ("bid validity", facts.bid_validity_days),
        ("project name", facts.short_name),
        ("scope of work", facts.work),
        ("mode", facts.mode),
        ("submission method", facts.submission),
    ):
        check(label, fact.source if fact is not None else None)
    for date_fact in facts.key_dates:
        check(date_fact.label.lower(), date_fact.source)
    for item in facts.eligibility:
        check(f"eligibility: {item.title.lower()}", item.source)
    for term in facts.terms:
        check(f"term: {term.kind.replace('_', ' ')}", term.source)
    for corrigendum in corrigenda:
        name = f"corrigendum {corrigendum.number}" if corrigendum.number else corrigendum.doc_label
        for change in corrigendum.changes:
            check(f"{name}: {change.label.lower()}", change.source)
    return names


def _describe_conflicts(timeline: Timeline) -> list[WatchOut]:
    out: list[WatchOut] = []
    for conflict in timeline.conflicts:
        out.append(
            WatchOut(
                severity="warning",
                code="date_conflict",
                message=conflict.message + " Check the portal for the latest date.",
                sources=[conflict.source],
            )
        )
    return out


def build_watch_outs(
    *,
    tender: Tender,
    all_facts: TenderFacts,
    all_corrigenda: list[CorrigendumFact],
    timeline: Timeline,
    coverage: list[DocumentCoverage],
    facts_verified: int,
    facts_total: int,
    corrigenda_failed: bool = False,
) -> list[WatchOut]:
    """Collect the warnings for one brief, most important first."""
    warnings: list[WatchOut] = []

    warnings.extend(_describe_conflicts(timeline))

    due = timeline.get(DateEvent.BID_DUE)
    if due is None or due.current_at is None:
        warnings.append(
            WatchOut(
                severity="warning",
                code="no_bid_due",
                message="The bid due date could not be confirmed from the documents. "
                "Check the portal.",
            )
        )
    else:
        portal = tender.closing_at
        if portal is not None and as_ist(portal).date() != as_ist(due.current_at).date():
            warnings.append(
                WatchOut(
                    severity="warning",
                    code="portal_date_differs",
                    message=(
                        f"The portal lists the bid due date as {format_ist(portal, has_time=False)}, "
                        f"but the documents and corrigenda give "
                        f"{format_ist(due.current_at, has_time=due.has_time)}. "
                        "Check the portal for the latest date."
                    ),
                    sources=[due.source] if due.source else [],
                )
            )
        note = extension_text(timeline)
        if note:
            warnings.append(
                WatchOut(
                    severity="info",
                    code="bid_due_extended",
                    message=f"The bid due date was {note}.",
                )
            )

    if corrigenda_failed:
        warnings.append(
            WatchOut(
                severity="warning",
                code="corrigenda_not_read",
                message="The corrigenda could not be read automatically, so the dates may be "
                "out of date. Read them on the portal.",
            )
        )
    for item in all_corrigenda:
        if item.unreadable:
            name = f"Corrigendum {item.number}" if item.number else item.doc_label
            reason = f" {item.note}" if item.note else ""
            warnings.append(
                WatchOut(
                    severity="warning",
                    code="corrigendum_unreadable",
                    message=f"{name} could not be read reliably.{reason} Check it on the portal.",
                )
            )

    for doc in coverage:
        if doc.unread_pages > 0:
            warnings.append(
                WatchOut(
                    severity="warning" if doc.is_corrigendum else "info",
                    code="pages_unread",
                    message=(
                        f"{doc.unread_pages} of {doc.page_count} pages of {doc.label} are "
                        "scanned images that were not read."
                    ),
                )
            )
        if doc.shown_pages is not None and doc.shown_pages < doc.page_count:
            warnings.append(
                WatchOut(
                    severity="info",
                    code="document_cut",
                    message=(
                        f"Only the first {doc.shown_pages} of {doc.page_count} pages of "
                        f"{doc.label} were used for this brief. Use Ask to search the rest."
                    ),
                )
            )

    left_out = facts_total - facts_verified
    if left_out > 0:
        names = _unverified_names(all_facts, all_corrigenda)
        listed = ", ".join(names[:6]) + ("..." if len(names) > 6 else "")
        detail = f" ({listed})" if listed else ""
        warnings.append(
            WatchOut(
                severity="info",
                code="facts_left_out",
                message=(
                    f"{left_out} of {facts_total} facts could not be matched to the document text "
                    f"and were left out of this brief{detail}."
                ),
            )
        )

    ocr_facts = sum(
        1
        for source in iter_sources(all_facts, all_corrigenda)
        if source.verified and source.from_ocr
    )
    if ocr_facts:
        warnings.append(
            WatchOut(
                severity="info",
                code="from_ocr",
                message=f"{ocr_facts} facts come from scanned pages read by OCR. "
                "Check the original for exact figures.",
            )
        )

    physical = timeline.get(DateEvent.PHYSICAL_SUBMISSION)
    if physical is not None and physical.derived:
        warnings.append(
            WatchOut(
                severity="info",
                code="date_derived",
                message="The date for physical submission is worked out from the rule "
                "'on the bid opening date' in the documents.",
                sources=[physical.source] if physical.source else [],
            )
        )

    warnings.sort(key=lambda item: 0 if item.severity == "warning" else 1)
    return warnings


def portal_timeline(tender: Tender) -> Timeline:
    """A timeline made only from the dates on the portal page (no documents read yet).

    The portal gives dates without trustworthy times, so every event is shown by day.
    """
    events: list[TimelineEvent] = []
    portal_source = FactSource(
        doc_label="Portal tender page",
        url=tender.source_url,
        verified=False,
        verification="portal",
    )

    def add(event: DateEvent, label: str, at) -> None:
        if at is not None:
            events.append(
                TimelineEvent(
                    event=event,
                    label=label,
                    original_at=at,
                    current_at=at,
                    has_time=False,
                    source=portal_source,
                )
            )

    add(DateEvent.INVITATION, "Tender invited", tender.published_at)
    add(DateEvent.PREBID_MEETING, "Pre-bid meeting", tender.pre_bid_meeting_at)
    if tender.closing_at is not None:
        original = tender.original_closing_at or tender.closing_at
        due = TimelineEvent(
            event=DateEvent.BID_DUE,
            label="Bid due",
            original_at=original,
            current_at=tender.closing_at,
            has_time=False,
            source=portal_source,
        )
        if not same_moment(
            original, tender.closing_at, first_has_time=False, second_has_time=False
        ):
            due.changes.append(
                TimelineChange(
                    corrigendum_label="Revised on the portal",
                    old_at=original,
                    new_at=tender.closing_at,
                    source=portal_source,
                )
            )
        events.append(due)
    add(DateEvent.TECHNICAL_OPENING, "Technical bids opened", tender.technical_opening_at)

    order = [
        DateEvent.INVITATION,
        DateEvent.PREBID_MEETING,
        DateEvent.BID_DUE,
        DateEvent.TECHNICAL_OPENING,
    ]
    events.sort(key=lambda item: order.index(item.event))
    extensions = 1 if any(item.changed for item in events if item.event == DateEvent.BID_DUE) else 0
    days: int | None = None
    if extensions and tender.original_closing_at and tender.closing_at:
        days = (as_ist(tender.closing_at).date() - as_ist(tender.original_closing_at).date()).days
    return Timeline(events=events, bid_due_extensions=extensions, bid_due_extended_days=days)


def add_portal_dates(timeline: Timeline, tender: Tender) -> list[DateEvent]:
    """Add dates the documents do not state, taken from the portal page (shown by day only).

    Some tenders, such as GeM bids, keep their dates on the portal and not in the documents.
    Returns the events that were added, so the brief can say where the date came from.
    """
    added: list[DateEvent] = []
    portal = portal_timeline(tender)
    for event in portal.events:
        if timeline.get(event.event) is None:
            timeline.events.append(event)
            added.append(event.event)
    if not added:
        return added
    timeline.events.sort(
        key=lambda item: (
            EVENT_ORDER.index(item.event) if item.event in EVENT_ORDER else len(EVENT_ORDER)
        )
    )
    if DateEvent.BID_DUE in added:
        timeline.bid_due_extensions = portal.bid_due_extensions
        timeline.bid_due_extended_days = portal.bid_due_extended_days
    return added
