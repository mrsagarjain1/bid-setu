"""The gold test tender (NHIDCL 2026_NHIDC_925785_1) as verified facts, plus page texts and a script.

Values come from the real NIT, RFP datasheet and corrigenda 1 to 4 of that tender.
"""

from __future__ import annotations

from datetime import datetime

from bid_setu.domain.brief import (
    AmountFact,
    CorrigendumChange,
    CorrigendumFact,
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
from bid_setu.domain.models import IST, DocumentKind


def ist(
    month: int, day: int, hour: int | None = None, minute: int = 0, year: int = 2026
) -> datetime:
    return datetime(year, month, day, hour or 0, minute, tzinfo=IST)


def source(
    page: int = 49,
    doc: str = "RFP",
    *,
    verified: bool = True,
    quote: str = "a quote",
    kind: DocumentKind = DocumentKind.RFP,
) -> FactSource:
    return FactSource(
        doc_id=f"doc_{doc.lower().replace(' ', '_')}",
        doc_kind=kind,
        doc_label=doc,
        page=page,
        quote=quote,
        verified=verified,
        verification="ok" if verified else "quote_not_found",
        url=f"https://nhidcl.com/{doc.lower().replace(' ', '_')}.pdf",
    )


def key_date(
    event: DateEvent,
    at: datetime | None,
    *,
    has_time: bool = True,
    note: str | None = None,
    label: str | None = None,
) -> DateFact:
    return DateFact(
        event=event,
        label=label or event.value.replace("_", " ").title(),
        at=at,
        has_time=has_time,
        note=note,
        source=source(),
    )


def change(
    field: DateEvent,
    old: datetime | None,
    new: datetime,
    *,
    has_time: bool = True,
    page: int = 1,
    doc: str = "Corrigendum",
) -> CorrigendumChange:
    return CorrigendumChange(
        field=field,
        label=field.value.replace("_", " ").title(),
        old_at=old,
        new_at=new,
        has_time=has_time,
        summary=f"{field.value} changed",
        source=source(page, doc, kind=DocumentKind.CORRIGENDUM),
    )


def gold_key_dates() -> list[DateFact]:
    return [
        key_date(DateEvent.INVITATION, ist(9, 10), has_time=False),
        key_date(DateEvent.QUERIES_DEADLINE, ist(10, 5, 11)),
        key_date(DateEvent.PREBID_MEETING, ist(10, 5, 15)),
        key_date(DateEvent.AUTHORITY_REPLY, ist(10, 12), has_time=False),
        key_date(DateEvent.BID_DOC_REQUEST_DEADLINE, ist(10, 25, 11)),
        key_date(DateEvent.BID_DUE, ist(10, 25, 11)),
        key_date(DateEvent.TECHNICAL_OPENING, ist(10, 26, 11)),
        key_date(
            DateEvent.PHYSICAL_SUBMISSION,
            None,
            note="Upto 11:00 hrs. IST on BID Opening Date",
        ),
    ]


def gold_corrigenda() -> list[CorrigendumFact]:
    c1 = CorrigendumFact(
        doc_id="doc_c1",
        doc_label="Corrigendum No. 1",
        number=1,
        issued_on=datetime(2026, 10, 1).date(),
        changes=[
            change(
                DateEvent.QUERIES_DEADLINE, ist(10, 5, 11), ist(10, 15, 11), doc="Corrigendum No. 1"
            ),
            change(
                DateEvent.PREBID_MEETING, ist(10, 5, 15), ist(10, 15, 15), doc="Corrigendum No. 1"
            ),
            change(
                DateEvent.AUTHORITY_REPLY,
                ist(10, 12),
                ist(10, 21),
                has_time=False,
                doc="Corrigendum No. 1",
            ),
        ],
    )
    # Corrigendum 2 quotes "current" dates one day later than the NIT and RFP give.
    c2 = CorrigendumFact(
        doc_id="doc_c2",
        doc_label="Corrigendum No. 2",
        number=2,
        issued_on=datetime(2026, 10, 22).date(),
        changes=[
            change(DateEvent.BID_DUE, ist(10, 26, 11), ist(11, 10, 11), doc="Corrigendum No. 2"),
            change(
                DateEvent.BID_DOC_REQUEST_DEADLINE,
                ist(10, 26, 11),
                ist(11, 10, 11),
                doc="Corrigendum No. 2",
            ),
            change(
                DateEvent.TECHNICAL_OPENING,
                ist(10, 27, 11),
                ist(11, 11, 11),
                doc="Corrigendum No. 2",
            ),
        ],
    )
    c3 = CorrigendumFact(
        doc_id="doc_c3",
        doc_label="Corrigendum No. 3",
        number=3,
        issued_on=datetime(2026, 11, 4).date(),
        changes=[
            change(DateEvent.BID_DUE, ist(11, 10, 11), ist(11, 25, 11), doc="Corrigendum No. 3"),
            change(
                DateEvent.TECHNICAL_OPENING,
                ist(11, 11, 11),
                ist(11, 26, 11),
                doc="Corrigendum No. 3",
            ),
        ],
    )
    c4 = CorrigendumFact(
        doc_id="doc_c4",
        doc_label="Corrigendum No. 4",
        number=4,
        issued_on=datetime(2026, 11, 18).date(),
        changes=[
            change(DateEvent.BID_DUE, ist(11, 25, 11), ist(12, 10, 11), doc="Corrigendum No. 4"),
            change(
                DateEvent.TECHNICAL_OPENING,
                ist(11, 26, 11),
                ist(12, 11, 11),
                doc="Corrigendum No. 4",
            ),
        ],
    )
    return [c1, c2, c3, c4]


def gold_facts() -> TenderFacts:
    return TenderFacts(
        short_name=TextFact(
            value="Singhpora-Vailoo twin tube tunnel on NH-244", source=source(1, "NIT")
        ),
        work=TextFact(
            value="Construction of a uni-directional twin tube tunnel with approach roads "
            "under Sinthan pass in Jammu and Kashmir",
            source=source(1, "NIT"),
        ),
        mode=TextFact(value="EPC", source=source(1, "NIT")),
        estimated_cost=AmountFact(value_inr=35_675_100_000, source=source(49)),
        bid_security=AmountFact(value_inr=356_751_000, source=source(49)),
        document_fee=AmountFact(value_inr=424_800, source=source(49)),
        completion_months=NumberFact(value=60, source=source(49)),
        maintenance_months=NumberFact(value=120, source=source(49)),
        bid_validity_days=NumberFact(value=120, source=source(49)),
        submission=TextFact(
            value="Online, plus physical bid security documents", source=source(49)
        ),
        key_dates=gold_key_dates(),
        eligibility=[
            EligibilityItem(
                kind="technical_capacity",
                title="Technical capacity",
                text="At least ₹1,000 crore of eligible project cost in the last 10 years.",
                amount_inr=10_000_000_000,
                source=source(23),
            ),
            EligibilityItem(
                kind="financial_capacity",
                title="Net worth",
                text="Net worth of at least ₹356.75 crore and turnover of ₹713.50 crore.",
                source=source(26),
            ),
            EligibilityItem(
                kind="joint_venture",
                title="Joint venture",
                text="Lead member at least 60 percent and other members at least 20 percent.",
                source=source(26),
            ),
        ],
        terms=[
            TermItem(
                kind="performance_security",
                text="Performance security within 30 days of the award letter.",
                source=source(49),
            )
        ],
        forms=[FormItem(name=f"Form {n}", source=source(3)) for n in range(1, 21)],
        notable=[
            NotableItem(
                text="Bid due date moved three times.",
                why="Plan against the latest date only.",
                source=source(49),
            )
        ],
    )
