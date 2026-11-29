"""Page text and scripted model replies for the gold tender, used by the service tests."""

from __future__ import annotations

from typing import Any

from bid_setu.domain.documents import PageText, TenderDocumentRecord
from bid_setu.domain.models import DocumentKind, Tender, TenderDocument
from fakes import make_record, make_tender

NIT_PAGES = [
    "NATIONAL HIGHWAYS & INFRASTRUCTURE DEVELOPMENT CORPORATION LIMITED\n"
    "NOTICE INVITING TENDER\n"
    "Construction of Uni-Directional Singhpora - Vailoo Twin Tube Tunnel (Under Sinthan pass) and "
    "its approach roads on Kishtwar - Vailoo - Khanabal section of NH-244 in the Union Territory "
    "of Jammu and Kashmir on EPC mode.\n"
    "Estimated Cost exclusive of GST (Rs. In Crore) 3567.51\n"
    "Bid Security (in Rs) 35,67,51,000\n"
    "Completion period 60 months",
    "Last date of Bid Submission 25.10.2026 up to 1100 Hrs\n"
    "The bidder shall submit the RFP document fee of Rs. 4,24,800 along with the bid.",
]

RFP_PAGES = [
    "SECTION-1 INSTRUCTIONS TO BIDDERS\nThe Authority invites bids for the project on EPC mode.",
    "Net worth of the bidder shall be at least Rs 356.75 crore and average annual turnover shall "
    "be at least Rs 713.50 crore for the last five years.",
    "SECTION-7\nDATASHEET\nBidding Schedule\n"
    "Invitation of RFP (NIT) 10.09.2026\n"
    "Last date for receiving queries 05.10.2026, 1100 Hrs\n"
    "Pre-BID meeting 05.10.2026, 1500 Hrs\n"
    "Authority response to queries latest by 12.10.2026\n"
    "Last date of Request for BID Document 25.10.2026, up to 1100 Hrs\n"
    "BID Due Date 25.10.2026, up to 1100 Hrs\n"
    "Physical Submission of Bid Documents upto 11:00 hrs. IST on BID Opening Date\n"
    "Technical bid opening 26.10.2026 after 1100 Hrs",
    "Performance security shall be provided within 30 days of the award letter. "
    "Bid validity period is 120 days from the bid due date. Maintenance period is 120 months.",
]

CORRIGENDUM_PAGES = {
    1: "CORRIGENDUM NO. 1 dated 01.10.2026\n"
    "The last date for receiving queries is extended from 05.10.2026, 1100 Hrs to 15.10.2026, "
    "1100 Hrs. The Pre-BID meeting on 05.10.2026, 1500 Hrs is rescheduled to 15.10.2026, 1500 Hrs.",
    2: "CORRIGENDUM NO. 2 dated 22.10.2026\n"
    "The BID Due Date is extended from 26.10.2026, up to 1100 Hrs to 10.11.2026, up to 1100 Hrs. "
    "Technical bid opening is rescheduled from 27.10.2026 to 11.11.2026.",
    3: "CORRIGENDUM NO. 3 dated 04.11.2026\n"
    "The BID Due Date is extended from 10.11.2026, up to 1100 Hrs to 25.11.2026, up to 1100 Hrs.",
    4: "CORRIGENDUM NO. 4 dated 18.11.2026\n"
    "The BID Due Date is extended from 25.11.2026, up to 1100 Hrs to 10.12.2026, up to 1100 Hrs.",
}


def src(doc: str, page: int, quote: str) -> dict[str, Any]:
    return {"doc": doc, "page": page, "quote": quote}


def core_reply(*, invent: bool = True) -> dict[str, Any]:
    """What a good model returns for the NIT and RFP, plus (when `invent`) things it made up."""
    reply: dict[str, Any] = {
        "short_name": {
            "value": "Singhpora-Vailoo twin tube tunnel, NH-244",
            "source": src(
                "D1", 1, "Construction of Uni-Directional Singhpora - Vailoo Twin Tube Tunnel"
            ),
        },
        "work": {
            "value": "Twin tube tunnel and approach roads on NH-244 in Jammu and Kashmir",
            "source": src(
                "D1", 1, "its approach roads on Kishtwar - Vailoo - Khanabal section of NH-244"
            ),
        },
        "mode": {
            "value": "EPC",
            "source": src("D1", 1, "in the Union Territory of Jammu and Kashmir on EPC mode"),
        },
        "estimated_cost": {
            "value_inr": 35675100000,
            "source": src("D1", 1, "Estimated Cost exclusive of GST (Rs. In Crore) 3567.51"),
        },
        "bid_security": {
            "value_inr": "35,67,51,000",
            "source": src("D1", 1, "Bid Security (in Rs) 35,67,51,000"),
        },
        "document_fee": {
            "value_inr": 424800,
            "source": src("D1", 2, "RFP document fee of Rs. 4,24,800 along with the bid"),
        },
        "completion_months": {"value": 60, "source": src("D1", 1, "Completion period 60 months")},
        "maintenance_months": {
            "value": 120,
            "source": src("D2", 4, "Maintenance period is 120 months"),
        },
        "bid_validity_days": {
            "value": 120,
            "source": src("D2", 4, "Bid validity period is 120 days from the bid due date"),
        },
        "key_dates": [
            {
                "event": "invitation",
                "label": "Invitation of RFP (NIT)",
                "at": "2026-09-10",
                "source": src("D2", 3, "Invitation of RFP (NIT) 10.09.2026"),
            },
            {
                "event": "queries_deadline",
                "label": "Last date for receiving queries",
                "at": "2026-10-05T11:00",
                "source": src("D2", 3, "Last date for receiving queries 05.10.2026, 1100 Hrs"),
            },
            {
                "event": "pre_bid_meeting",
                "label": "Pre-BID meeting",
                "at": "2026-10-05T15:00",
                "source": src("D2", 3, "Pre-BID meeting 05.10.2026, 1500 Hrs"),
            },
            {
                "event": "authority_reply",
                "label": "Authority response",
                "at": "2026-10-12",
                "source": src("D2", 3, "Authority response to queries latest by 12.10.2026"),
            },
            {
                "event": "bid_due",
                "label": "BID Due Date",
                "at": "2026-10-25T11:00",
                "source": src("D2", 3, "BID Due Date 25.10.2026, up to 1100 Hrs"),
            },
            {
                "event": "technical_opening",
                "label": "Technical bid opening",
                "at": "2026-10-26T11:00",
                "source": src("D2", 3, "Technical bid opening 26.10.2026 after 1100 Hrs"),
            },
            {
                "event": "physical_submission",
                "label": "Physical submission",
                "at": None,
                "note": "Upto 11:00 hrs. IST on BID Opening Date",
                "source": src(
                    "D2",
                    3,
                    "Physical Submission of Bid Documents upto 11:00 hrs. IST on BID Opening Date",
                ),
            },
        ],
        "eligibility": [
            {
                "kind": "financial_capacity",
                "title": "Net worth and turnover",
                "text": "Net worth of at least Rs 356.75 crore and turnover of Rs 713.50 crore.",
                "amount_inr": 3567500000,
                "source": src("D2", 2, "Net worth of the bidder shall be at least Rs 356.75 crore"),
            },
        ],
        "terms": [
            {
                "kind": "performance_security",
                "text": "Performance security within 30 days of the award letter.",
                "source": src(
                    "D2",
                    4,
                    "Performance security shall be provided within 30 days of the award letter",
                ),
            },
        ],
        "forms": [{"name": "Form 1", "source": src("D2", 1, "Instructions to Bidders")}],
        "notable": [],
    }
    if invent:
        reply["terms"].append(
            {
                "kind": "liquidated_damages",
                "text": "Liquidated damages of 0.1 percent per day.",
                "source": src(
                    "D2", 4, "Liquidated damages shall be levied at 0.1 percent per day of delay"
                ),
            }
        )
        reply["eligibility"].append(
            {
                "kind": "technical_capacity",
                "title": "Technical capacity",
                "text": "Cost of similar work of Rs 1,000 crore.",
                "amount_inr": 10000000000,
                "source": src("D2", 2, "average annual turnover shall be at least Rs 713.50 crore"),
            }
        )
    return reply


def corrigenda_reply(
    first_token: int = 3, numbers: tuple[int, ...] = (1, 2, 3, 4)
) -> dict[str, Any]:
    """The model's reading of corrigenda 1 to 4 (tokens D3 to D6)."""
    entries: list[dict[str, Any]] = []
    changes = {
        1: [
            (
                "queries_deadline",
                "2026-10-05T11:00",
                "2026-10-15T11:00",
                "extended from 05.10.2026, 1100 Hrs to 15.10.2026, 1100 Hrs",
            ),
            (
                "pre_bid_meeting",
                "2026-10-05T15:00",
                "2026-10-15T15:00",
                "Pre-BID meeting on 05.10.2026, 1500 Hrs is rescheduled to 15.10.2026, 1500 Hrs",
            ),
        ],
        2: [
            (
                "bid_due",
                "2026-10-26T11:00",
                "2026-11-10T11:00",
                "extended from 26.10.2026, up to 1100 Hrs to 10.11.2026, up to 1100 Hrs",
            ),
            (
                "technical_opening",
                "2026-10-27",
                "2026-11-11",
                "rescheduled from 27.10.2026 to 11.11.2026",
            ),
        ],
        3: [
            (
                "bid_due",
                "2026-11-10T11:00",
                "2026-11-25T11:00",
                "extended from 10.11.2026, up to 1100 Hrs to 25.11.2026, up to 1100 Hrs",
            ),
        ],
        4: [
            (
                "bid_due",
                "2026-11-25T11:00",
                "2026-12-10T11:00",
                "extended from 25.11.2026, up to 1100 Hrs to 10.12.2026, up to 1100 Hrs",
            ),
        ],
    }
    issued = {1: "2026-10-01", 2: "2026-10-22", 3: "2026-11-04", 4: "2026-11-18"}
    for offset, number in enumerate(numbers):
        token = f"D{first_token + offset}"
        entries.append(
            {
                "doc": token,
                "number": number,
                "issued_on": issued[number],
                "unreadable": False,
                "changes": [
                    {
                        "field": field,
                        "label": field.replace("_", " "),
                        "old_at": old,
                        "new_at": new,
                        "summary": f"{field} changed",
                        "source": src(token, 1, quote),
                    }
                    for field, old, new, quote in changes[number]
                ],
                "other_changes": [],
            }
        )
    return {"corrigenda": entries}


def build_gold_records(
    tender: Tender | None = None,
    *,
    corrigenda: tuple[int, ...] = (1, 2, 3, 4),
) -> tuple[Tender, list[TenderDocumentRecord], list[PageText]]:
    """The tender with its read documents: NIT, RFP and the given corrigenda."""
    tender = tender or make_tender()
    records: list[TenderDocumentRecord] = []
    pages: list[PageText] = []
    portal_labels: dict[str, str] = {}
    nit, nit_pages = make_record(
        tender, kind=DocumentKind.NIT, label="NIT", pages=NIT_PAGES, order_index=0
    )
    rfp, rfp_pages = make_record(
        tender, kind=DocumentKind.RFP, label="RFP", pages=RFP_PAGES, order_index=1
    )
    records += [nit, rfp]
    pages += nit_pages + rfp_pages
    for index, number in enumerate(corrigenda):
        record, page_rows = make_record(
            tender,
            kind=DocumentKind.CORRIGENDUM,
            label=f"Corrigendum No. {number}",
            pages=[CORRIGENDUM_PAGES[number]],
            order_index=10 + index,
            corrigendum_no=number,
        )
        records.append(record)
        pages += page_rows
    portal_labels = {r.id: r.label for r in records}
    # The portal page lists the same documents (document ids depend only on tender id and url).
    tender = tender.model_copy(
        update={
            "documents": [
                TenderDocument(kind=r.kind, label=portal_labels[r.id], url=r.url) for r in records
            ]
        }
    )
    return tender, records, pages
