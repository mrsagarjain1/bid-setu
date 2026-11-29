"""The brief service: facts are checked against the pages, the timeline is built in code."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from pydantic import SecretStr

from bid_setu.brief.service import (
    BriefService,
    amounts_for_write_back,
    compute_input_signature,
    prepare_core_documents,
    split_documents,
)
from bid_setu.core.config import Settings
from bid_setu.core.exceptions import (
    ConflictError,
    LlmError,
    LlmNotConfiguredError,
    NotFoundError,
    ValidationAppError,
)
from bid_setu.domain.brief import BriefStatus, DateEvent, TenderFacts
from bid_setu.domain.documents import PageText
from bid_setu.domain.models import IST, DocumentKind
from fakes import (
    FakeLlm,
    InMemoryBriefs,
    InMemoryDocuments,
    InMemoryPages,
    InMemoryTenders,
    make_record,
    make_tender,
)
from gold import source
from gold_docs import build_gold_records, core_reply, corrigenda_reply


def _settings(**overrides: Any) -> Settings:
    base: dict[str, Any] = {
        "mongodb_uri": SecretStr("mongodb://localhost:27017"),
        "aws_bearer_token_bedrock": SecretStr("test-token"),
        "_env_file": None,
    }
    return Settings(**{**base, **overrides})


class Env:
    """A brief service wired to in-memory repositories and a scripted model."""

    def __init__(
        self, llm: FakeLlm | None = None, *, tender=None, records=None, pages=None, **settings
    ):
        built = build_gold_records(tender)
        self.tender = built[0]
        self.records = records if records is not None else built[1]
        self.pages = pages if pages is not None else built[2]
        self.llm = llm or FakeLlm(
            {"brief-core": [core_reply()], "brief-corrigenda": [corrigenda_reply()]}
        )
        self.tenders = InMemoryTenders([self.tender])
        self.documents = InMemoryDocuments()
        self.page_store = InMemoryPages()
        self.briefs = InMemoryBriefs()
        self.documents.items = {r.id: r for r in self.records}
        self.page_store.add(self.pages)
        self.service = BriefService(
            settings=_settings(**settings),
            llm=self.llm,
            tenders=self.tenders,  # type: ignore[arg-type]
            documents=self.documents,  # type: ignore[arg-type]
            pages=self.page_store,  # type: ignore[arg-type]
            briefs=self.briefs,  # type: ignore[arg-type]
        )

    @property
    def stored_tender(self):
        return self.tenders.items[self.tender.id]


# ----------------------------------------------------------------------------- happy path


async def test_brief_of_the_gold_tender_is_verified_and_invented_facts_are_left_out():
    env = Env()
    result = await env.service.generate(env.tender.id)
    brief = result.brief
    assert result.regenerated is True

    facts = brief.facts
    assert facts.estimated_cost.value_inr == 35_675_100_000 and facts.estimated_cost.source.verified
    assert facts.bid_security.value_inr == 356_751_000 and facts.bid_security.source.verified
    assert facts.document_fee.value_inr == 424_800
    assert facts.estimated_cost.source.doc_label == "NIT" and facts.estimated_cost.source.page == 1

    invented_term = next(t for t in facts.terms if t.kind == "liquidated_damages")
    assert invented_term.source.verified is False
    assert invented_term.source.verification == "quote_not_found"
    wrong_amount = next(e for e in facts.eligibility if e.kind == "technical_capacity")
    assert wrong_amount.source.verified is False
    assert wrong_amount.source.verification == "amount_not_in_quote"
    assert brief.facts_total - brief.facts_verified == 2

    assert "Liquidated" not in brief.one_page_markdown
    assert "Technical capacity" not in brief.one_page_markdown
    assert "Net worth and turnover" in brief.one_page_markdown
    left_out = next(w for w in brief.watch_outs if w.code == "facts_left_out")
    assert "2 of" in left_out.message


async def test_timeline_and_five_line_follow_the_corrigenda():
    env = Env()
    brief = (await env.service.generate(env.tender.id)).brief
    due = brief.timeline.get(DateEvent.BID_DUE)
    assert [c.corrigendum_no for c in due.changes] == [2, 3, 4]
    assert brief.timeline.bid_due_extensions == 3 and brief.timeline.bid_due_extended_days == 46
    assert (
        "Bid due 10 Dec 2026, 11:00 IST (extended 3 times, 46 days later in all)" in brief.five_line
    )
    # corrigendum 2 quotes 26 Oct as the current bid due date and 27 Oct for the opening
    conflicts = {c.event for c in brief.timeline.conflicts}
    assert conflicts == {DateEvent.BID_DUE, DateEvent.TECHNICAL_OPENING}
    # in this script only corrigendum 2 moves the opening date (to 11 Nov), and physical
    # submission follows the opening date
    opening = brief.timeline.get(DateEvent.TECHNICAL_OPENING)
    physical = brief.timeline.get(DateEvent.PHYSICAL_SUBMISSION)
    assert physical.derived
    assert physical.current_at.astimezone(IST).date() == opening.current_at.astimezone(IST).date()
    assert (physical.current_at.hour, physical.current_at.minute) == (11, 0)  # time from the rule
    assert [w.code for w in brief.watch_outs].count("date_conflict") == 2


async def test_a_tender_whose_documents_have_no_dates_gets_the_portal_date_and_a_note():
    # GeM-style bids keep their dates on the portal. The model finds none in the documents.
    reply = core_reply(invent=False)
    reply["key_dates"] = []
    llm = FakeLlm({"brief-core": [reply], "brief-corrigenda": [{"corrigenda": []}]})
    env = Env(llm)
    for record in list(env.documents.items.values()):
        if record.kind == DocumentKind.CORRIGENDUM:
            del env.documents.items[record.id]
    brief = (await env.service.generate(env.tender.id)).brief
    due = brief.timeline.get(DateEvent.BID_DUE)
    assert due is not None and due.has_time is False
    assert due.current_at == env.tender.closing_at
    codes = [w.code for w in brief.watch_outs]
    assert "date_from_portal" in codes and "no_bid_due" not in codes
    assert "Bid due 10 Dec 2026" in brief.five_line


async def test_the_five_line_tells_the_reader_to_check_the_portal_when_dates_conflict():
    env = Env()
    brief = (await env.service.generate(env.tender.id)).brief
    assert "Check the portal: the dates disagree" in brief.five_line  # corrigendum 2 conflicts


async def test_amounts_and_brief_fields_are_written_to_the_tender():
    env = Env()
    result = await env.service.generate(env.tender.id)
    tender = env.stored_tender
    assert tender.estimated_value_inr == 35_675_100_000.0
    assert tender.emd_inr == 356_751_000.0
    assert tender.document_fee_inr == 424_800.0
    assert tender.amounts_source == "brief"
    assert tender.ai.summary == result.brief.five_line
    assert tender.ai.brief_signature == result.brief.input_signature
    assert (tender.ai.bid_due_extensions, tender.ai.bid_due_extended_days) == (3, 46)
    assert "Net worth" in tender.ai.search_text
    assert set(result.amounts_written) == {
        "estimated_value_inr",
        "emd_inr",
        "document_fee_inr",
        "amounts_source",
    }


async def test_the_prompts_name_each_document_and_use_the_extraction_effort():
    env = Env()
    await env.service.generate(env.tender.id)
    core, corrigenda = env.llm.calls_for("brief-core")[0], env.llm.calls_for("brief-corrigenda")[0]
    assert (
        "<<DOC D1 | NIT | 2 pages>>" in core["user"]
        and "<<DOC D2 | RFP | 4 pages>>" in core["user"]
    )
    assert "[[PAGE 3]]" in core["user"] and "BID Due Date 25.10.2026" in core["user"]
    assert "Corrigendum No. 2" in corrigenda["user"] and "<<DOC D6 |" in corrigenda["user"]
    assert core["effort"] == "medium" and corrigenda["effort"] == "medium"
    assert "CORRIGENDUM NO. 4" not in core["user"]  # corrigenda are read in their own call


async def test_a_second_request_returns_the_stored_brief_without_asking_the_model_again():
    env = Env()
    first = (await env.service.generate(env.tender.id)).brief
    again = await env.service.generate(env.tender.id)
    assert again.regenerated is False and again.brief.generated_at == first.generated_at
    assert len(env.llm.calls) == 2
    status, _ = await env.service.state_of(env.tender.id)
    assert status == BriefStatus.READY


async def test_force_makes_the_brief_again():
    env = Env()
    env.llm.scripts["brief-core"].append(core_reply())
    env.llm.scripts["brief-corrigenda"].append(corrigenda_reply())
    await env.service.generate(env.tender.id)
    again = await env.service.generate(env.tender.id, force=True)
    assert again.regenerated is True and len(env.llm.calls) == 4


async def test_a_new_corrigendum_makes_the_brief_stale_and_it_is_remade():
    env = Env(tender=None)
    env.llm.scripts["brief-core"].append(core_reply())
    env.llm.scripts["brief-corrigenda"].append(corrigenda_reply(numbers=(1, 2, 3, 4)))
    await env.service.generate(env.tender.id)

    extra, extra_pages = make_record(
        env.tender,
        kind=DocumentKind.CORRIGENDUM,
        label="Corrigendum No. 5",
        pages=["CORRIGENDUM NO. 5 The BID Due Date is extended from 10.12.2026 to 20.12.2026."],
        order_index=20,
        corrigendum_no=5,
    )
    env.documents.items[extra.id] = extra
    env.page_store.add(extra_pages)
    status, stale = await env.service.state_of(env.tender.id)
    assert status == BriefStatus.STALE and stale is not None

    result = await env.service.generate(env.tender.id)
    assert result.regenerated is True
    prompt = env.llm.calls_for("brief-corrigenda")[-1]["user"]
    assert "Corrigendum No. 5" in prompt
    assert (await env.service.state_of(env.tender.id))[0] == BriefStatus.READY


# ----------------------------------------------------------------------------- failures


async def test_if_only_the_corrigenda_call_fails_the_brief_is_still_made_with_a_warning():
    llm = FakeLlm({"brief-core": [core_reply()], "brief-corrigenda": [LlmError("rate limited")]})
    env = Env(llm)
    brief = (await env.service.generate(env.tender.id)).brief
    codes = [w.code for w in brief.watch_outs]
    assert "corrigenda_not_read" in codes and codes.count("corrigendum_unreadable") == 4
    due = brief.timeline.get(DateEvent.BID_DUE)
    assert due.current_at == due.original_at and not due.changes  # only the original date is known
    assert all(c.unreadable for c in brief.corrigenda) and len(brief.corrigenda) == 4


async def test_if_the_core_call_fails_nothing_is_stored_and_a_retry_is_allowed():
    llm = FakeLlm(
        {
            "brief-core": [LlmError("model down"), core_reply()],
            "brief-corrigenda": [corrigenda_reply(), corrigenda_reply()],
        }
    )
    env = Env(llm)
    with pytest.raises(LlmError):
        await env.service.generate(env.tender.id)
    assert env.briefs.items == {} and env.stored_tender.ai.summary is None
    assert (await env.service.generate(env.tender.id)).regenerated is True  # not stuck "busy"


async def test_without_documents_or_a_key_the_error_says_what_is_missing():
    empty = Env(records=[], pages=[])
    with pytest.raises(ValidationAppError, match="No readable"):
        await empty.service.generate(empty.tender.id)

    built_tender, records, pages = build_gold_records(corrigenda=(1,))
    only_corrigendum = Env(
        records=[r for r in records if r.kind == DocumentKind.CORRIGENDUM], pages=pages
    )
    with pytest.raises(ValidationAppError):
        await only_corrigendum.service.generate(only_corrigendum.tender.id)

    no_key = Env(aws_bearer_token_bedrock=None)
    no_key.llm.configured = False
    with pytest.raises(LlmNotConfiguredError):
        await no_key.service.generate(no_key.tender.id)

    with pytest.raises(NotFoundError):
        await Env().service.generate("tnd_missing")
    assert built_tender is not None


async def test_a_stored_up_to_date_brief_is_served_even_without_a_key():
    env = Env()
    await env.service.generate(env.tender.id)
    env.llm.configured = False
    assert (await env.service.generate(env.tender.id)).regenerated is False


async def test_two_requests_for_one_tender_do_not_run_together():
    class SlowLlm(FakeLlm):
        async def complete_json(self, **kwargs: Any):
            await asyncio.sleep(0.05)
            return await super().complete_json(**kwargs)

    env = Env(SlowLlm({"brief-core": [core_reply()], "brief-corrigenda": [corrigenda_reply()]}))
    first = asyncio.create_task(env.service.generate(env.tender.id))
    await asyncio.sleep(0.01)
    with pytest.raises(ConflictError):
        await env.service.generate(env.tender.id)
    assert (await first).regenerated is True


# ----------------------------------------------------------------------------- what the model sees


async def test_a_corrigendum_with_no_readable_text_is_reported_and_not_sent_to_the_model():
    tender, records, pages = build_gold_records(corrigenda=(1,))
    blank, blank_pages = make_record(
        tender,
        kind=DocumentKind.CORRIGENDUM,
        label="Utility",
        pages=["", "", ""],
        order_index=30,
        unread_pages=[1, 2, 3],
    )
    llm = FakeLlm(
        {"brief-core": [core_reply()], "brief-corrigenda": [corrigenda_reply(numbers=(1,))]}
    )
    env = Env(llm, records=[*records, blank], pages=[*pages, *blank_pages])
    brief = (await env.service.generate(env.tender.id)).brief
    prompt = llm.calls_for("brief-corrigenda")[0]["user"]
    assert "Utility" not in prompt and "D4" not in prompt
    utility = next(c for c in brief.corrigenda if c.doc_label == "Utility")
    assert utility.unreadable and "no readable text" in utility.note
    codes = [w.code for w in brief.watch_outs]
    assert "corrigendum_unreadable" in codes and "pages_unread" in codes


async def test_pages_beyond_the_token_budget_are_dropped_and_the_reader_is_told():
    tender = make_tender()
    big_pages = [
        f"Clause {n}. " + ("The contractor shall comply with the conditions. " * 90)
        for n in range(1, 41)
    ]
    nit, nit_pages = make_record(
        tender,
        kind=DocumentKind.NIT,
        label="NIT",
        pages=["NIT page one", "NIT page two"],
        order_index=0,
    )
    rfp, rfp_pages = make_record(
        tender, kind=DocumentKind.RFP, label="RFP", pages=big_pages, order_index=1
    )
    llm = FakeLlm({"brief-core": [{}]})
    env = Env(
        llm,
        tender=tender,
        records=[nit, rfp],
        pages=[*nit_pages, *rfp_pages],
        brief_max_input_tokens=10_000,
    )
    brief = (await env.service.generate(env.tender.id)).brief
    rfp_doc = next(d for d in brief.documents if d.label == "RFP")
    assert 2 <= rfp_doc.pages_read < 40
    prompt = llm.calls_for("brief-core")[0]["user"]
    assert "[[PAGE 1]]" in prompt and "[[PAGE 40]]" not in prompt and "pages are shown" in prompt
    cut = next(w for w in brief.watch_outs if w.code == "document_cut")
    assert "of 40 pages of RFP" in cut.message
    # an empty reply is fine: nothing is invented, the brief just has no facts
    assert brief.facts_total == 0


def test_prepare_core_documents_keeps_the_nit_whole_and_two_pages_of_every_document():
    tender, records, pages = build_gold_records()
    by_doc: dict[str, dict[int, PageText]] = {}
    for page in pages:
        by_doc.setdefault(page.doc_id, {})[page.page_no] = page
    core, _ = split_documents(records)
    prepared = prepare_core_documents(core, by_doc, budget_tokens=6_010)  # leaves ~10 tokens
    assert [d.token for d in prepared] == ["D1", "D2"]
    assert [len(d.shown) for d in prepared] == [2, 2]
    assert tender.id


def test_split_documents_orders_corrigenda_by_number_and_ignores_failed_files():
    tender, records, _ = build_gold_records()
    records.reverse()
    failed, _ = make_record(
        tender, kind=DocumentKind.RFP, label="Broken", pages=["x"], order_index=50
    )
    failed.status = failed.status.__class__("failed")
    core, corrigenda = split_documents([*records, failed])
    assert [r.kind for r in core] == [DocumentKind.RFP, DocumentKind.NIT] or len(core) == 2
    assert [r.corrigendum_no for r in corrigenda] == [1, 2, 3, 4]
    assert all(r.label != "Broken" for r in core)


def test_the_input_signature_changes_with_documents_model_and_limits():
    _, records, _ = build_gold_records()
    base = compute_input_signature(records, model="m", max_input_tokens=1, max_corrigendum_pages=1)
    assert base == compute_input_signature(
        list(reversed(records)), model="m", max_input_tokens=1, max_corrigendum_pages=1
    )
    assert base != compute_input_signature(
        records[:-1], model="m", max_input_tokens=1, max_corrigendum_pages=1
    )
    assert base != compute_input_signature(
        records, model="other", max_input_tokens=1, max_corrigendum_pages=1
    )
    assert base != compute_input_signature(
        records, model="m", max_input_tokens=2, max_corrigendum_pages=1
    )
    changed = records[0].model_copy(update={"content_sha256": "different"})
    assert base != compute_input_signature(
        [changed, *records[1:]], model="m", max_input_tokens=1, max_corrigendum_pages=1
    )


# ----------------------------------------------------------------------------- amounts


def test_amounts_are_written_back_only_when_they_look_sane():
    facts = TenderFacts()
    assert amounts_for_write_back(facts) == {
        "estimated_value_inr": None,
        "emd_inr": None,
        "document_fee_inr": None,
    }
    from bid_setu.domain.brief import AmountFact

    good = TenderFacts(
        estimated_cost=AmountFact(value_inr=10**9, source=source()),
        bid_security=AmountFact(value_inr=10**7, source=source()),
        document_fee=AmountFact(value_inr=10**5, source=source()),
    )
    assert amounts_for_write_back(good) == {
        "estimated_value_inr": 10**9,
        "emd_inr": 10**7,
        "document_fee_inr": 10**5,
    }
    absurd = TenderFacts(
        estimated_cost=AmountFact(value_inr=5, source=source()),
        bid_security=AmountFact(value_inr=10**10, source=source()),
        document_fee=AmountFact(value_inr=10**9, source=source()),
    )
    assert amounts_for_write_back(absurd) == {
        "estimated_value_inr": None,
        "emd_inr": None,
        "document_fee_inr": None,
    }
    bigger_than_cost = TenderFacts(
        estimated_cost=AmountFact(value_inr=10**8, source=source()),
        bid_security=AmountFact(value_inr=10**9, source=source()),
    )
    assert amounts_for_write_back(bigger_than_cost)["emd_inr"] is None


async def test_a_cost_that_contradicts_the_bid_security_is_not_trusted_or_written_to_the_card():
    # A consultancy RFP shows the cost of the supervised WORKS (4,989 crore) with the right digits
    # on the right page, next to a Rs 10 lakh bid security. The quote check passes; the share does not.
    reply = core_reply(invent=False)
    reply["estimated_cost"] = {
        "value_inr": 35675100000,
        "source": {
            "doc": "D1",
            "page": 1,
            "quote": "Estimated Cost exclusive of GST (Rs. In Crore) 3567.51",
        },
    }
    reply["bid_security"] = {
        "value_inr": 1000000,
        "source": {"doc": "D1", "page": 1, "quote": "Bid Security (in Rs) 35,67,51,000"},
    }
    # make the bid security quote say 10,00,000 so it verifies for its own amount
    pages = list(build_gold_records()[2])
    nit_page = next(p for p in pages if p.text.startswith("NATIONAL HIGHWAYS"))
    nit_page.text = nit_page.text.replace(
        "Bid Security (in Rs) 35,67,51,000", "Bid Security (in Rs) 10,00,000"
    )
    reply["bid_security"]["source"]["quote"] = "Bid Security (in Rs) 10,00,000"
    llm = FakeLlm({"brief-core": [reply], "brief-corrigenda": [corrigenda_reply()]})
    env = Env(llm, pages=pages)
    brief = (await env.service.generate(env.tender.id)).brief
    cost = brief.facts.estimated_cost
    assert cost.source.verified is False
    assert cost.source.verification == "implausible_with_bid_security"
    assert brief.facts.bid_security.source.verified is True
    assert "Estimated cost" not in brief.one_page_markdown and "Cost ₹" not in brief.five_line
    stored = env.stored_tender
    assert stored.estimated_value_inr is None and stored.emd_inr == 1_000_000.0
    left_out = next(w for w in brief.watch_outs if w.code == "facts_left_out")
    assert "estimated cost" in left_out.message


def test_the_share_check_leaves_normal_amounts_alone():
    from bid_setu.brief.facts import downgrade_implausible
    from bid_setu.domain.brief import AmountFact

    normal = TenderFacts(
        estimated_cost=AmountFact(value_inr=35_675_100_000, source=source()),
        bid_security=AmountFact(value_inr=356_751_000, source=source()),  # exactly 1 percent
    )
    assert downgrade_implausible(normal).estimated_cost.source.verified is True
    only_cost = TenderFacts(estimated_cost=AmountFact(value_inr=10**9, source=source()))
    assert downgrade_implausible(only_cost).estimated_cost.source.verified is True
    absurd = TenderFacts(
        estimated_cost=AmountFact(value_inr=10**6, source=source()),
        bid_security=AmountFact(value_inr=10**6 * 5, source=source()),  # five times the cost
    )
    assert downgrade_implausible(absurd).estimated_cost.source.verified is False


async def test_an_amount_given_by_the_portal_is_not_replaced():
    tender = make_tender().model_copy(update={"estimated_value_inr": 5_000_000.0})
    env = Env(tender=tender)
    env.tenders.items[env.tender.id] = tender
    await env.service.generate(tender.id)
    stored = env.stored_tender
    assert stored.estimated_value_inr == 5_000_000.0
    assert stored.emd_inr == 356_751_000.0 and stored.amounts_source == "brief"
