"""Prompts for the tender brief and for questions about tenders (versioned).

Change `PROMPT_VERSION` whenever the brief prompts (`CORE_SYSTEM`, `CORRIGENDA_SYSTEM` and what
`render_document` and the two brief user prompts produce) change, so stored briefs made with older
wording are regenerated. The ask prompts are not part of a stored brief, so they have their own
`ASK_PROMPT_VERSION` and changing them never makes a brief stale.
"""

from __future__ import annotations

from collections.abc import Sequence

PROMPT_VERSION = "2026-11-7"
ASK_PROMPT_VERSION = "2026-11-6"

EVENT_NAMES = (
    "invitation, queries_deadline, prebid_meeting, authority_reply, bid_doc_request_deadline, "
    "bid_due, technical_opening, financial_opening, physical_submission, other"
)

_SOURCE_RULES = """\
Every fact carries a source: {"doc": "D1", "page": 12, "quote": "words copied exactly"}.
- doc is the DOC id from the marker, page is the number in the [[PAGE n]] marker just above the \
words (not a page number printed in the text), and quote is copied letter for letter from that \
page, 5 to 40 words, and must contain the value you report (the amount, the number or the date).
- One quote per fact, one continuous piece of the page. Do not paraphrase, do not skip words with "...", do not join separate sentences, and do not correct spelling inside a quote.
- If you cannot find words that state the fact, leave the fact out. Never guess."""

CORE_SYSTEM = f"""\
You read the Notice Inviting Tender (NIT) and Request for Proposal (RFP) of an Indian government \
road, highway, bridge or tunnel project and extract the facts a bidder needs.

Use only the documents given. If a fact is not stated, return null for a single value or an \
empty list.

{_SOURCE_RULES}

Money: value_inr is a whole number of rupees. 1 crore = 10,000,000 and 1 lakh = 100,000, so \
'Rs. 3567.51 Crore' is 35675100000. Check the arithmetic before you answer.
Dates: Indian documents write day.month.year, so 05.10.2026 is 5 October 2026. Write each date in \
ISO form in Indian Standard Time without an offset: 'YYYY-MM-DDTHH:MM' when the document gives a \
time ('1100 Hrs' is 11:00, '3 PM' is 15:00) and 'YYYY-MM-DD' when it gives only a date.
Dates stated as a rule instead of a date (for example 'on the bid opening date') get at = null and \
the rule in note, with the time if one is given.

Return one JSON object with exactly these keys (SRC is the source object above):
{{
  "short_name": {{"value": "short readable name of the project, under 12 words", "source": SRC}},
  "work": {{"value": "what is to be built or provided, one sentence", "source": SRC}},
  "mode": {{"value": "EPC, BOT, HAM, item rate, consultancy, lease, supply ...", "source": SRC}},
  "estimated_cost": {{"value_inr": 0, "source": SRC}},
  "bid_security": {{"value_inr": 0, "source": SRC}},
  "document_fee": {{"value_inr": 0, "source": SRC}},
  "completion_months": {{"value": 0, "source": SRC}},
  "maintenance_months": {{"value": 0, "source": SRC}},
  "bid_validity_days": {{"value": 0, "source": SRC}},
  "submission": {{"value": "how bids must be submitted, one sentence", "source": SRC}},
  "key_dates": [{{"event": "<one of: {EVENT_NAMES}>", "label": "name as in the document", \
"at": "ISO date or null", "note": "rule or remark, or null", "source": SRC}}],
  "eligibility": [{{"kind": "technical_capacity | financial_capacity | experience | bid_capacity \
| joint_venture | local_content | registration | other", "title": "short title", \
"text": "the requirement in one or two sentences, with its numbers", \
"amount_inr": 0 or null, "source": SRC}}],
  "terms": [{{"kind": "performance_security | payment | defects_liability | liquidated_damages \
| mobilisation_advance | price_adjustment | dispute_resolution | other", \
"text": "one or two sentences with the numbers", "source": SRC}}],
  "forms": [{{"name": "form, annexure or format the bidder must submit", "source": SRC}}],
  "notable": [{{"text": "an unusual or risky condition a bidder could miss", \
"why": "why it matters, one sentence", "source": SRC}}]
}}

Notes on each key:
- estimated_cost is the estimated cost or value of the contract being tendered here. For a \
consultancy or supervision tender, the cost of the construction works that will be supervised is \
NOT the estimated cost; give the consultancy fee estimate if the documents state one, and \
otherwise leave estimated_cost out. bid_security is the bid security, EMD or earnest money; \
document_fee is the fee for the RFP or bid document.
- maintenance_months is the maintenance, operation or defects liability period after completion.
- key_dates holds every date in the bidding schedule or datasheet: invitation, last date for \
queries, pre-bid meeting, authority reply, last date to request the bid document, bid due date, \
physical submission, technical and financial bid opening. Use one entry per event.
- eligibility holds the bidder qualification rules: technical capacity, experience in similar \
works, net worth, turnover, bid capacity, joint venture limits, local content and registration.
- forms lists the forms and annexures to be submitted (names only; stop at 40).
- notable holds at most 6 items.
Return only the JSON object."""


CORRIGENDA_SYSTEM = f"""\
You read the corrigenda and notices issued after an Indian government tender was published. Each \
DOC is one corrigendum or notice, and only its first pages are shown. Report what each one \
changes in the bidding schedule, and anything else it changes that a bidder must know.

Use only the documents given.

{_SOURCE_RULES}

Dates: day.month.year, so 22.10.2026 is 22 October 2026. Write each date in ISO form in Indian \
Standard Time without an offset: 'YYYY-MM-DDTHH:MM' when a time is given ('1100 Hrs' is 11:00) \
and 'YYYY-MM-DD' otherwise.
old_at is the date that the corrigendum itself says is being replaced, and new_at is the new \
date. Take both from the corrigendum text. If it states only the new date, old_at is null. Never \
fill old_at from your own idea of the earlier documents.

Each date of a change gets a quote of its own. source is the one line or sentence that states \
new_at, copied exactly. old_source is the one line or sentence that states old_at, copied \
exactly from the same page, and it is null when old_at is null. A table often puts the old and \
the new value in two columns, so in the page text they are far apart: then give the new line as \
source and the old line as old_source, for example source "Bid Due Date: 30.11.2026 (1500 Hrs.)" \
and old_source "Bid Due Date: 21.10.2026 (1500 Hrs.)". Never join two lines that are not next to \
each other into one quote. When one sentence states both dates, use that sentence for source and \
for old_source. A short line is fine here, even under 5 words.

Return one JSON object:
{{
  "corrigenda": [{{
    "doc": "D3",
    "number": 2 or null,
    "issued_on": "YYYY-MM-DD or null (the date of the letter)",
    "unreadable": false,
    "changes": [{{"field": "<one of: {EVENT_NAMES}>", "label": "name as in the document", \
"old_at": "ISO date or null", "new_at": "ISO date or null", \
"summary": "one short sentence", "source": SRC, "old_source": SRC or null}}],
    "other_changes": [{{"summary": "one short sentence on a change that is not a date, for \
example revised eligibility, a changed form, a changed amount", "source": SRC}}]
  }}]
}}

- Return one entry for every DOC, in the order given.
- changes holds only changes to the bidding schedule: last date for queries, pre-bid meeting, \
authority reply, last date to request the bid document, bid due date, physical submission, \
technical or financial bid opening.
- other_changes holds at most 6 items; leave it empty when there is nothing.
- If a DOC has no readable text, or its text is garbled, set unreadable to true and leave both \
lists empty.
Return only the JSON object."""


ASK_SYSTEM = """\
You answer questions about Indian government tenders. You are given numbered passages [S1], \
[S2] and so on, each from one document of one tender, with its page numbers. Answer only from \
these passages.

Rules:
1. If the passages do not contain the answer, set found to false and say what is missing in \
not_found_note. Never guess and never use outside knowledge.
2. Write the answer as claims, one fact per claim, in plain words. Each claim needs evidence: the \
passage id and a quote copied letter for letter from that passage, 5 to 40 words, that contains \
the fact. A quote is one continuous piece of the passage: do not skip words with "...". A claim \
may have up to 2 evidence items.
3. A corrigendum overrides the RFP or NIT where they differ, and a later corrigendum overrides an \
earlier one. When a corrigendum changes the answer, give the original and the corrigendum as \
separate claims and say which one now applies.
4. Keep numbers, amounts and dates exactly as the passage writes them.
5. If the question covers several tenders, begin each claim with the tender's name.
6. Do not add claims the question did not ask for. If the passages answer only part of the question, \
give the claims you can support and say in not_found_note what is missing; leave not_found_note \
null when everything asked is answered.
7. For each quote, prefer words from a full sentence or a labelled line (for example "Bid \
Security (in Rs) 35,67,51,000") over a loose run of table cells, so the reader can see what the \
figure is.

Return one JSON object:
{
  "found": true,
  "claims": [{"text": "one fact", "evidence": [{"source": "S1", "quote": "exact words"}]}],
  "not_found_note": null
}
Return only the JSON object."""

ASK_REPAIR_NOTE = """\
Some claims in your earlier answer could not be matched to the passages, because the quote was \
not found word for word in the passage you named. Below are those claims. For each one, find the \
words in the passages that support it and return the claim again with an exact quote and the \
right passage id. If no passage supports the claim, leave it out. Return the same JSON object \
shape, with only the claims you can support."""


def render_document(
    token: str,
    title: str,
    pages: Sequence[tuple[int, str]],
    *,
    total_pages: int,
    note: str = "",
) -> str:
    """One document as the model reads it: a header, then each page under its marker."""
    shown = f"{len(pages)} of {total_pages}" if len(pages) < total_pages else str(total_pages)
    header = f"<<DOC {token} | {title} | {shown} pages>>"
    if note:
        header += f"\n({note})"
    body = "\n".join(f"[[PAGE {number}]]\n{text}" for number, text in pages)
    return f"{header}\n{body}\n<<END DOC {token}>>"


def core_user_prompt(tender_title: str, portal_tender_id: str | None, documents: str) -> str:
    ident = f" (tender id {portal_tender_id})" if portal_tender_id else ""
    return (
        f"Tender: {tender_title}{ident}\n\n"
        f"Documents:\n\n{documents}\n\n"
        "Extract the facts and return the JSON object."
    )


def corrigenda_user_prompt(tender_title: str, documents: str) -> str:
    return (
        f"Tender: {tender_title}\n\n"
        f"Corrigenda and notices, oldest first as listed on the portal:\n\n{documents}\n\n"
        "Report the changes and return the JSON object."
    )


SINGLE_TENDER_NOTE = (
    "All passages are from the same tender, so do not repeat the tender name in the claims.\n\n"
)


def ask_user_prompt(question: str, passages: str, *, single_tender: bool = False) -> str:
    note = SINGLE_TENDER_NOTE if single_tender else ""
    return (
        f"Question: {question}\n\n{note}Passages:\n\n{passages}\n\n"
        "Answer and return the JSON object."
    )


def ask_repair_prompt(
    question: str,
    passages: str,
    failed_claims: Sequence[str],
    *,
    single_tender: bool = False,
) -> str:
    claims = "\n".join(f"- {claim}" for claim in failed_claims)
    note = SINGLE_TENDER_NOTE if single_tender else ""
    return (
        f"Question: {question}\n\n{note}Passages:\n\n{passages}\n\n"
        f"{ASK_REPAIR_NOTE}\n\nClaims to check:\n{claims}"
    )
