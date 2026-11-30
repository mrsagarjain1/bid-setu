"""Writes the brief (five lines, one page) from verified facts, in code.

Only facts whose quote was found on the cited page are used here. Nothing the model wrote is shown
unless it passed that check, and the amounts, dates and counts are formatted by code.
"""

from __future__ import annotations

from collections.abc import Iterable

from bid_setu.domain.brief import (
    DEADLINE_EVENTS,
    CorrigendumFact,
    DateEvent,
    EligibilityItem,
    FactSource,
    TenderFacts,
    Timeline,
    TimelineEvent,
    WatchOut,
)
from bid_setu.domain.formatting import (
    LAKH,
    format_amount_short,
    format_ist,
    format_rupees,
)
from bid_setu.domain.models import Tender

ELIGIBILITY_ORDER = (
    "technical_capacity",
    "financial_capacity",
    "experience",
    "bid_capacity",
    "joint_venture",
    "local_content",
    "registration",
)
"""Which kinds of eligibility rule lead the five-line brief, most important first."""

MAX_FORMS_SHOWN = 15
MAX_SEARCH_TEXT_CHARS = 30_000


def is_verified(source: FactSource | None) -> bool:
    return source is not None and source.verified


def trusted_facts(facts: TenderFacts) -> TenderFacts:
    """A copy of the facts that keeps only the ones whose source was verified."""

    def keep[T](item: T | None) -> T | None:
        return item if item is not None and is_verified(item.source) else None  # type: ignore[attr-defined]

    def keep_all[T](items: Iterable[T]) -> list[T]:
        return [item for item in items if is_verified(item.source)]  # type: ignore[attr-defined]

    return TenderFacts(
        short_name=keep(facts.short_name),
        work=keep(facts.work),
        mode=keep(facts.mode),
        estimated_cost=keep(facts.estimated_cost),
        bid_security=keep(facts.bid_security),
        document_fee=keep(facts.document_fee),
        completion_months=keep(facts.completion_months),
        maintenance_months=keep(facts.maintenance_months),
        bid_validity_days=keep(facts.bid_validity_days),
        submission=keep(facts.submission),
        key_dates=keep_all(facts.key_dates),
        eligibility=keep_all(facts.eligibility),
        terms=keep_all(facts.terms),
        forms=keep_all(facts.forms),
        notable=keep_all(facts.notable),
    )


def trusted_corrigenda(corrigenda: list[CorrigendumFact]) -> list[CorrigendumFact]:
    """Corrigenda with only the verified changes and notes."""
    return [
        item.model_copy(
            update={
                "changes": [c for c in item.changes if c.source.verified],
                "notes": [n for n in item.notes if n.source.verified],
            }
        )
        for item in corrigenda
    ]


def describe_amount(value_inr: int | float) -> str:
    """'₹35.68 cr (₹35,67,51,000)' for large amounts, '₹4,200' for small ones."""
    if value_inr >= LAKH:
        return f"{format_amount_short(value_inr)} ({format_rupees(value_inr)})"
    return format_rupees(value_inr)


def format_count(value: float) -> str:
    return str(int(value)) if float(value).is_integer() else f"{value:g}"


def cite(source: FactSource | None) -> str:
    """'RFP, p.49' for a source with a page, an empty string otherwise."""
    if source is None or source.page is None:
        return ""
    label = source.doc_label or "document"
    return f"{label}, p.{source.page}"


def _cell(text: str) -> str:
    return " ".join(text.replace("|", "/").split())


def _with_cite(text: str, source: FactSource | None) -> str:
    reference = cite(source)
    return f"{text} _({reference})_" if reference else text


def current_date_text(event: TimelineEvent) -> str:
    if event.current_at is None:
        return f"Rule: {event.note}" if event.note else "not stated"
    text = format_ist(event.current_at, has_time=event.has_time)
    if event.derived:
        text += " (worked out from the opening date)"
    return text


def history_text(event: TimelineEvent) -> str:
    """'Originally 25 Oct 2026, 11:00 IST. Corrigendum 2: 10 Nov 2026, 11:00 IST; ...'"""
    if not event.changes:
        return ""
    parts = [f"Originally {format_ist(event.original_at, has_time=event.has_time)}."]
    steps = [
        f"{change.corrigendum_label}: {format_ist(change.new_at, has_time=event.has_time)}"
        for change in event.changes
    ]
    return " ".join([*parts, "; ".join(steps) + "."])


def extension_text(timeline: Timeline) -> str:
    """'extended 3 times, +46 days' when the bid due date moved, else an empty string."""
    count = timeline.bid_due_extensions
    if not count:
        return ""
    times = "once" if count == 1 else f"{count} times"
    days = timeline.bid_due_extended_days
    if days is not None and days > 0:
        return f"extended {times}, {days} days later in all"
    return f"changed {times}"


def eligibility_highlights(items: list[EligibilityItem], *, count: int = 3) -> list[str]:
    """The most useful eligibility rules for one line: one per kind, with the amount when there is one."""
    chosen: list[EligibilityItem] = []
    for kind in (*ELIGIBILITY_ORDER, "other"):
        of_kind = [
            item
            for item in items
            if (item.kind if item.kind in ELIGIBILITY_ORDER else "other") == kind
        ]
        if not of_kind:
            continue
        chosen.append(next((item for item in of_kind if item.amount_inr), of_kind[0]))
        if len(chosen) == count:
            break
    labels: list[str] = []
    for item in chosen:
        title = item.title.strip() or item.kind.replace("_", " ").title()
        labels.append(
            f"{title} {format_amount_short(item.amount_inr)}" if item.amount_inr else title
        )
    return labels


def render_five_line(
    tender: Tender,
    facts: TenderFacts,
    timeline: Timeline,
    *,
    check_portal: bool = False,
) -> str:
    """Up to five lines: what, money, time, dates, who can bid. Lines without facts are skipped."""
    lines: list[str] = []

    name = facts.short_name.value if facts.short_name else tender.title
    if len(name) > 160:
        name = name[:157].rstrip() + "..."
    mode = f" ({facts.mode.value})" if facts.mode else ""
    lines.append(f"{name}{mode}")

    money: list[str] = []
    if facts.estimated_cost:
        money.append(f"Cost {format_amount_short(facts.estimated_cost.value_inr)}")
    if facts.bid_security:
        money.append(f"Bid security {format_amount_short(facts.bid_security.value_inr)}")
    if facts.document_fee:
        money.append(f"RFP fee {format_amount_short(facts.document_fee.value_inr)}")
    if money:
        lines.append(" | ".join(money))

    period: list[str] = []
    if facts.completion_months:
        period.append(f"Complete in {format_count(facts.completion_months.value)} months")
    if facts.maintenance_months:
        period.append(f"{format_count(facts.maintenance_months.value)} months of maintenance")
    if facts.bid_validity_days:
        period.append(f"bid valid {format_count(facts.bid_validity_days.value)} days")
    if period:
        text = ", then ".join(period[:2]) + ("; " + period[2] if len(period) > 2 else "")
        lines.append(text[0].upper() + text[1:] if text else text)

    due = timeline.get(DateEvent.BID_DUE)
    if due is not None and due.current_at is not None:
        text = f"Bid due {format_ist(due.current_at, has_time=due.has_time)}"
        note = extension_text(timeline)
        if note:
            text += f" ({note})"
        prebid = timeline.get(DateEvent.PREBID_MEETING)
        if prebid is not None and prebid.current_at is not None:
            text += f"; pre-bid meeting {format_ist(prebid.current_at, has_time=prebid.has_time)}"
        if check_portal:
            text += ". Check the portal: the dates disagree"
        lines.append(text)

    highlights = eligibility_highlights(facts.eligibility)
    if highlights:
        lines.append("Eligibility: " + "; ".join(highlights))

    return "\n".join(lines[:5])


def _key_numbers_table(facts: TenderFacts) -> list[str]:
    rows: list[tuple[str, str]] = []
    if facts.estimated_cost:
        rows.append(
            (
                "Estimated cost",
                _with_cite(
                    describe_amount(facts.estimated_cost.value_inr), facts.estimated_cost.source
                ),
            )
        )
    if facts.bid_security:
        rows.append(
            (
                "Bid security",
                _with_cite(
                    describe_amount(facts.bid_security.value_inr), facts.bid_security.source
                ),
            )
        )
    if facts.document_fee:
        rows.append(
            (
                "RFP fee",
                _with_cite(
                    describe_amount(facts.document_fee.value_inr), facts.document_fee.source
                ),
            )
        )
    if facts.completion_months:
        rows.append(
            (
                "Completion period",
                _with_cite(
                    f"{format_count(facts.completion_months.value)} months",
                    facts.completion_months.source,
                ),
            )
        )
    if facts.maintenance_months:
        rows.append(
            (
                "Maintenance period",
                _with_cite(
                    f"{format_count(facts.maintenance_months.value)} months",
                    facts.maintenance_months.source,
                ),
            )
        )
    if facts.bid_validity_days:
        rows.append(
            (
                "Bid validity",
                _with_cite(
                    f"{format_count(facts.bid_validity_days.value)} days",
                    facts.bid_validity_days.source,
                ),
            )
        )
    if facts.submission:
        rows.append(("Submission", _with_cite(facts.submission.value, facts.submission.source)))
    if not rows:
        return []
    out = ["## Key numbers", "", "| Item | Value |", "| --- | --- |"]
    out.extend(f"| {_cell(label)} | {_cell(value)} |" for label, value in rows)
    return out


def _dates_table(timeline: Timeline) -> list[str]:
    shown = [
        event
        for event in timeline.events
        if event.event in (*DEADLINE_EVENTS, DateEvent.INVITATION)
        and (event.current_at is not None or event.note)
    ]
    if not shown:
        return []
    out = ["## Dates (after corrigenda)", "", "| Event | Date | History |", "| --- | --- | --- |"]
    for event in shown:
        out.append(
            f"| {_cell(event.label)} | {_cell(current_date_text(event))} | "
            f"{_cell(history_text(event))} |"
        )
    return out


def render_one_page(
    tender: Tender, facts: TenderFacts, timeline: Timeline, watch_outs: list[WatchOut]
) -> str:
    """The one-page brief in Markdown."""
    title = facts.short_name.value if facts.short_name else tender.title
    out: list[str] = [f"# {title}", ""]
    summary = " | ".join(
        part
        for part in (
            facts.work.value if facts.work else "",
            f"Mode: {facts.mode.value}" if facts.mode else "",
            f"Tender ID: {tender.portal_tender_id}" if tender.portal_tender_id else "",
        )
        if part
    )
    if summary:
        out.extend([summary, ""])

    for block in (_key_numbers_table(facts), _dates_table(timeline)):
        if block:
            out.extend([*block, ""])

    if facts.eligibility:
        out.extend(["## Who can bid", ""])
        for item in facts.eligibility:
            out.append(f"- **{item.title}:** {_with_cite(item.text, item.source)}")
        out.append("")

    if facts.terms:
        out.extend(["## Key terms", ""])
        for term in facts.terms:
            out.append(f"- {_with_cite(term.text, term.source)}")
        out.append("")

    if facts.forms:
        names = [form.name for form in facts.forms]
        shown_names = names[:MAX_FORMS_SHOWN]
        extra = len(names) - len(shown_names)
        out.extend(["## Forms to submit", ""])
        out.append("; ".join(shown_names) + (f"; and {extra} more" if extra > 0 else ""))
        out.append("")

    if facts.notable:
        out.extend(["## Worth noticing", ""])
        for item in facts.notable:
            why = f" {item.why}" if item.why else ""
            out.append(f"- {_with_cite(item.text, item.source)}{why}")
        out.append("")

    if watch_outs:
        out.extend(["## Watch out", ""])
        for item in watch_outs:
            prefix = "**Check:** " if item.severity == "warning" else ""
            out.append(f"- {prefix}{item.message}")
        out.append("")

    return "\n".join(out).rstrip() + "\n"


def _left_out(item: CorrigendumFact) -> tuple[str, FactSource | None]:
    """What of one corrigendum failed the quote check: the names, and a source to open."""
    missed_changes = [c for c in item.changes if not c.source.verified]
    missed_notes = [n for n in item.notes if not n.source.verified]
    names = [c.label for c in missed_changes]
    if missed_notes:
        count = len(missed_notes)
        names.append(f"{count} other change{'' if count == 1 else 's'}")
    sources = [c.source for c in missed_changes] + [n.source for n in missed_notes]
    return ", ".join(names), (sources[0] if sources else None)


def render_corrigenda(corrigenda: list[CorrigendumFact]) -> str:
    """What each corrigendum changed, in Markdown (for the deeper view).

    Only changes whose quote was found on the page are listed, like everywhere else in the brief.
    A change that failed the check is named in a line of its own, with a link to the page, so the
    reader knows to read the corrigendum itself.
    """
    if not corrigenda:
        return ""
    out: list[str] = ["## Corrigenda", ""]
    for item in corrigenda:
        heading = f"Corrigendum {item.number}" if item.number else item.doc_label
        issued = f", issued {item.issued_on:%d %b %Y}".replace(" 0", " ") if item.issued_on else ""
        out.append(f"### {heading}{issued}")
        if item.unreadable:
            out.append("This document could not be read reliably. Check it on the portal.")
        for change in item.changes:
            if not change.source.verified:
                continue
            new = format_ist(change.new_at, has_time=change.has_time)
            old = (
                f" (was {format_ist(change.old_at, has_time=change.has_time)})"
                if change.old_at is not None
                else ""
            )
            out.append(f"- {change.label}: {new}{old} _({cite(change.source)})_")
        for note in item.notes:
            if not note.source.verified:
                continue
            out.append(f"- {note.summary} _({cite(note.source)})_")
        left_out, where = _left_out(item)
        if left_out:
            reference = cite(where) if where is not None and where.doc_label else ""
            link = f" _({reference})_" if reference else ""
            out.append(
                f"- **Check:** not shown, because the quote was not found on the page: "
                f"{left_out}. Read the corrigendum itself.{link}"
            )
        out.append("")
    return "\n".join(out).rstrip() + "\n"


def build_search_text(tender: Tender, facts: TenderFacts, corrigenda: list[CorrigendumFact]) -> str:
    """Text of the brief that the tender list search looks into."""
    parts: list[str] = []
    for single in (facts.short_name, facts.work, facts.mode, facts.submission):
        if single:
            parts.append(single.value)
    for item in facts.eligibility:
        parts.extend([item.title, item.text])
    parts.extend(term.text for term in facts.terms)
    parts.extend(form.name for form in facts.forms)
    for note in facts.notable:
        parts.extend([note.text, note.why])
    for corrigendum in corrigenda:
        parts.extend(n.summary for n in corrigendum.notes)
        parts.extend(c.summary for c in corrigendum.changes if c.summary)
    text = "\n".join(part for part in parts if part)
    return text[:MAX_SEARCH_TEXT_CHARS]
