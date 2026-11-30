"""Turns the model's loose extraction into checked facts (every source verified against the pages)."""

from __future__ import annotations

from datetime import date, datetime

from bid_setu.brief.schemas import (
    RawAmount,
    RawChange,
    RawCore,
    RawCorrigenda,
    RawNumber,
    RawSource,
    RawText,
    parse_moment,
)
from bid_setu.brief.verify import SourceVerifier
from bid_setu.domain.brief import (
    EVENT_LABELS,
    AmountFact,
    CorrigendumChange,
    CorrigendumFact,
    CorrigendumNote,
    DateEvent,
    DateFact,
    EligibilityItem,
    FactSource,
    FormItem,
    NotableItem,
    NumberFact,
    TenderFacts,
    TermItem,
    TextFact,
)
from bid_setu.domain.documents import parse_corrigendum_number
from bid_setu.domain.models import IST

_EVENT_ALIASES = {
    "bid_submission": DateEvent.BID_DUE,
    "bid_submission_deadline": DateEvent.BID_DUE,
    "bid_due_date": DateEvent.BID_DUE,
    "last_date_of_bid_submission": DateEvent.BID_DUE,
    "bid_opening": DateEvent.TECHNICAL_OPENING,
    "technical_bid_opening": DateEvent.TECHNICAL_OPENING,
    "opening_of_technical_bids": DateEvent.TECHNICAL_OPENING,
    "financial_bid_opening": DateEvent.FINANCIAL_OPENING,
    "pre_bid_meeting": DateEvent.PREBID_MEETING,
    "prebid": DateEvent.PREBID_MEETING,
    "queries": DateEvent.QUERIES_DEADLINE,
    "last_date_for_queries": DateEvent.QUERIES_DEADLINE,
    "last_date_for_receiving_queries": DateEvent.QUERIES_DEADLINE,
    "authority_response": DateEvent.AUTHORITY_REPLY,
    "authority_response_to_queries": DateEvent.AUTHORITY_REPLY,
    "last_date_of_request_for_bid_document": DateEvent.BID_DOC_REQUEST_DEADLINE,
    "request_for_bid_document": DateEvent.BID_DOC_REQUEST_DEADLINE,
    "nit": DateEvent.INVITATION,
    "invitation_of_rfp": DateEvent.INVITATION,
}


def normalize_event(value: str | None) -> DateEvent:
    key = (value or "").strip().lower().replace("-", "_").replace(" ", "_")
    try:
        return DateEvent(key)
    except ValueError:
        return _EVENT_ALIASES.get(key, DateEvent.OTHER)


def _source(raw: RawSource | None, verifier: SourceVerifier, **checks) -> FactSource:
    if raw is None:
        return FactSource(verification="missing_source")
    return verifier.check(raw.doc, raw.page, raw.quote, **checks)


def build_facts(raw: RawCore, verifier: SourceVerifier) -> TenderFacts:
    """Verify and convert the core extraction (NIT and RFP) into TenderFacts."""
    facts = TenderFacts()

    def text(item: RawText | None) -> TextFact | None:
        if item is None or not item.value.strip():
            return None
        return TextFact(value=item.value.strip(), source=_source(item.source, verifier))

    def amount(item: RawAmount | None) -> AmountFact | None:
        if item is None or item.value_inr <= 0:
            return None
        return AmountFact(
            value_inr=item.value_inr,
            source=_source(item.source, verifier, amount_inr=item.value_inr),
        )

    def number(item: RawNumber | None) -> NumberFact | None:
        if item is None or item.value <= 0:
            return None
        return NumberFact(
            value=item.value, source=_source(item.source, verifier, number=item.value)
        )

    facts.short_name = text(raw.short_name)
    facts.work = text(raw.work)
    facts.mode = text(raw.mode)
    facts.estimated_cost = amount(raw.estimated_cost)
    facts.bid_security = amount(raw.bid_security)
    facts.document_fee = amount(raw.document_fee)
    facts.completion_months = number(raw.completion_months)
    facts.maintenance_months = number(raw.maintenance_months)
    facts.bid_validity_days = number(raw.bid_validity_days)
    facts.submission = text(raw.submission)

    for item in raw.key_dates:
        event = normalize_event(item.event)
        at, has_time = parse_moment(item.at)
        if at is None and not (item.note and item.note.strip()):
            continue
        checks = {"dates": [(at, has_time)]} if at is not None else {}
        facts.key_dates.append(
            DateFact(
                event=event,
                label=item.label.strip() or EVENT_LABELS[event],
                at=at,
                has_time=has_time,
                note=(item.note or "").strip() or None,
                source=_source(item.source, verifier, **checks),
            )
        )

    for item in raw.eligibility:
        if not item.text.strip():
            continue
        checks = {"amount_inr": item.amount_inr} if item.amount_inr else {}
        facts.eligibility.append(
            EligibilityItem(
                kind=item.kind.strip().lower() or "other",
                title=item.title.strip() or item.kind.replace("_", " ").title(),
                text=item.text.strip(),
                amount_inr=item.amount_inr or None,
                source=_source(item.source, verifier, **checks),
            )
        )

    for item in raw.terms:
        if item.text.strip():
            facts.terms.append(
                TermItem(
                    kind=item.kind.strip().lower() or "other",
                    text=item.text.strip(),
                    source=_source(item.source, verifier),
                )
            )

    seen_forms: set[str] = set()
    for item in raw.forms:
        name = item.name.strip()
        key = name.casefold()
        if name and key not in seen_forms:
            seen_forms.add(key)
            facts.forms.append(FormItem(name=name, source=_source(item.source, verifier)))

    for item in raw.notable[:8]:
        if item.text.strip():
            facts.notable.append(
                NotableItem(
                    text=item.text.strip(),
                    why=item.why.strip(),
                    source=_source(item.source, verifier),
                )
            )
    return facts


SECURITY_SHARE_RANGE = (0.0005, 0.10)
"""A bid security is normally between 0.05% and 10% of the contract value."""


def downgrade_implausible(facts: TenderFacts) -> TenderFacts:
    """Mark the estimated cost as unconfirmed when it contradicts the bid security.

    A quote check cannot tell that a figure is for the wrong thing: the cost of the works that a
    consultant will supervise sits in the consultancy RFP and has the right digits on the right
    page. When the stated bid security is a tiny or an impossible share of the stated cost, the two
    cannot both describe the same contract, so the cost (the figure that is easy to confuse) is not
    trusted.
    """
    cost, security = facts.estimated_cost, facts.bid_security
    if (
        cost is None
        or security is None
        or not cost.source.verified
        or not security.source.verified
        or cost.value_inr <= 0
    ):
        return facts
    share = security.value_inr / cost.value_inr
    low, high = SECURITY_SHARE_RANGE
    if not low <= share <= high:
        facts.estimated_cost = cost.model_copy(
            update={
                "source": cost.source.model_copy(
                    update={"verified": False, "verification": "implausible_with_bid_security"}
                )
            }
        )
    return facts


def _parse_day(value: str | None) -> date | None:
    moment, _ = parse_moment(value)
    if moment is None:
        return None
    return moment.astimezone(IST).date()


def _checked_old_date(
    change: RawChange,
    corrigendum_doc: str,
    old_at: datetime,
    old_time: bool,
    verifier: SourceVerifier,
) -> datetime | None:
    """The old date of a change if a quote shows it, otherwise None.

    A table keeps the old and the new value in separate blocks, so the old date has a quote of its
    own (`old_source`). When the model gives none, the quote of the new date is tried, because one
    sentence can state both. An old date that no quote shows is not trusted, and the change keeps
    only its checked new date.
    """
    own = change.old_source
    quote = own if own is not None and own.quote.strip() else change.source
    shown = verifier.check(
        quote.doc or change.source.doc or corrigendum_doc,
        quote.page,
        quote.quote,
        dates=[(old_at, old_time)],
    )
    return old_at if shown.verified else None


def build_corrigenda(raw: RawCorrigenda, verifier: SourceVerifier) -> list[CorrigendumFact]:
    """Verify and convert the corrigenda extraction into CorrigendumFact items.

    The new date is checked against the quote of the change. The old date is checked against its
    own quote, so a corrigendum that sets the two in separate table columns can still pass.
    """
    result: list[CorrigendumFact] = []
    for item in raw.corrigenda:
        document = verifier.document(item.doc)
        if document is None:
            continue
        number = item.number or parse_corrigendum_number(document.label, document.url)
        changes: list[CorrigendumChange] = []
        for change in item.changes:
            old_at, old_time = parse_moment(change.old_at)
            new_at, new_time = parse_moment(change.new_at)
            if new_at is not None:
                source = verifier.check(
                    change.source.doc or item.doc,
                    change.source.page,
                    change.source.quote,
                    dates=[(new_at, new_time)],
                )
                if old_at is not None:
                    old_at = _checked_old_date(change, item.doc, old_at, old_time, verifier)
            else:
                source = verifier.check(
                    change.source.doc or item.doc,
                    change.source.page,
                    change.source.quote,
                    dates=[(old_at, old_time)] if old_at is not None else [],
                )
            event = normalize_event(change.field)
            changes.append(
                CorrigendumChange(
                    field=event,
                    label=change.label.strip() or EVENT_LABELS[event],
                    old_at=old_at,
                    new_at=new_at,
                    has_time=new_time if new_at is not None else old_time,
                    summary=change.summary.strip(),
                    source=source,
                )
            )
        notes = [
            CorrigendumNote(
                summary=note.summary.strip(),
                source=verifier.check(
                    note.source.doc or item.doc, note.source.page, note.source.quote
                ),
            )
            for note in item.other_changes[:8]
            if note.summary.strip()
        ]
        result.append(
            CorrigendumFact(
                doc_id=document.doc_id,
                doc_label=document.label,
                number=number,
                issued_on=_parse_day(item.issued_on),
                unreadable=item.unreadable,
                changes=changes,
                notes=notes,
            )
        )
    return result


def iter_sources(facts: TenderFacts, corrigenda: list[CorrigendumFact]):
    """Every FactSource held by the facts and corrigenda (used for counts and watch-outs)."""
    singles = (
        facts.short_name,
        facts.work,
        facts.mode,
        facts.estimated_cost,
        facts.bid_security,
        facts.document_fee,
        facts.completion_months,
        facts.maintenance_months,
        facts.bid_validity_days,
        facts.submission,
    )
    for item in singles:
        if item is not None:
            yield item.source
    for date_fact in facts.key_dates:
        if date_fact.source is not None:
            yield date_fact.source
    for group in (facts.eligibility, facts.terms, facts.forms, facts.notable):
        for item in group:
            yield item.source
    for corrigendum in corrigenda:
        for change in corrigendum.changes:
            yield change.source
        for note in corrigendum.notes:
            yield note.source


def count_sources(facts: TenderFacts, corrigenda: list[CorrigendumFact]) -> tuple[int, int]:
    """Return (total, verified) numbers of sourced facts."""
    sources = list(iter_sources(facts, corrigenda))
    return len(sources), sum(1 for s in sources if s.verified)
