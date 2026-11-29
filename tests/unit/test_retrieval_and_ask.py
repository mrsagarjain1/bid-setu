"""Hybrid retrieval and questions answered with verified citations."""

from __future__ import annotations

import re
from typing import Any

import pytest
from pydantic import SecretStr
from pymongo.errors import OperationFailure

from bid_setu.core.config import Settings
from bid_setu.core.exceptions import (
    LlmError,
    LlmNotConfiguredError,
    NotFoundError,
    ServiceUnavailableError,
    ValidationAppError,
)
from bid_setu.domain.documents import ChunkHit, TenderChunk
from bid_setu.domain.models import DocumentKind
from bid_setu.ingest.service import build_chunks
from bid_setu.rag.ask import (
    AskService,
    claim_support_issues,
    parse_source_ref,
    tender_label,
)
from bid_setu.rag.retrieval import Retriever, fuse_rankings
from fakes import (
    FakeLlm,
    InMemoryChunks,
    InMemoryDocuments,
    InMemoryPages,
    InMemoryTenders,
    make_record,
    make_tender,
)

RFP_P1 = (
    "SECTION-1 INSTRUCTIONS TO BIDDERS. The Authority invites bids for the project on EPC mode."
)
RFP_P2 = (
    "Net worth of the bidder shall be at least Rs 356.75 crore and average annual turnover shall "
    "be at least Rs 713.50 crore for the last five years."
)
RFP_P3 = (
    "SECTION-7 DATASHEET. BID Due Date 25.10.2026, up to 1100 Hrs. Last date of Request for BID "
    "Document 25.10.2026, up to 1100 Hrs. Bid Security (in Rs) 35,67,51,000."
)
C4_P1 = (
    "CORRIGENDUM NO. 4 dated 18.11.2026. The BID Due Date is extended from 25.11.2026, up to 1100 Hrs "
    "to 10.12.2026, up to 1100 Hrs."
)


def _settings(**overrides: Any) -> Settings:
    base: dict[str, Any] = {
        "mongodb_uri": SecretStr("mongodb://localhost:27017"),
        "aws_bearer_token_bedrock": SecretStr("test-token"),
        "_env_file": None,
    }
    return Settings(**{**base, **overrides})


def ev(source: str, quote: str) -> dict[str, str]:
    return {"source": source, "quote": quote}


class Env:
    """Two tenders with read documents, searchable through in-memory repositories."""

    def __init__(self, llm: FakeLlm | None = None, **settings: Any) -> None:
        self.tender = make_tender()
        self.other = make_tender(
            portal_id="2026_NHIDC_926049_1",
            title="Construction of Major bridge at Design Ch. 28+200 of Hunli-Anini Road",
        )
        self.tenders = InMemoryTenders([self.tender, self.other])
        self.documents, self.pages, self.chunks = (
            InMemoryDocuments(),
            InMemoryPages(),
            InMemoryChunks(),
        )
        self.rfp, rfp_pages = make_record(
            self.tender,
            kind=DocumentKind.RFP,
            label="RFP",
            pages=[RFP_P1, RFP_P2, RFP_P3],
            order_index=1,
        )
        self.c4, c4_pages = make_record(
            self.tender,
            kind=DocumentKind.CORRIGENDUM,
            label="Corrigendum No. 4",
            pages=[C4_P1],
            order_index=13,
            corrigendum_no=4,
        )
        self.bridge, bridge_pages = make_record(
            self.other,
            kind=DocumentKind.RFP,
            label="RFP",
            pages=["Bid security for the bridge is Rs 2,50,00,000 and the work has 30 months."],
        )
        for record, pages, tender in (
            (self.rfp, rfp_pages, self.tender),
            (self.c4, c4_pages, self.tender),
            (self.bridge, bridge_pages, self.other),
        ):
            self.documents.items[record.id] = record
            self.pages.add(pages)
            self.chunks.items.update(
                {
                    c.id: c
                    for c in build_chunks(
                        tender, record, pages, max_words=500, overlap_words=100, batch_id="b1"
                    )
                }
            )
        self.llm = llm or FakeLlm()
        self.settings = _settings(**settings)
        self.service = AskService(
            settings=self.settings,
            llm=self.llm,
            retriever=Retriever(self.chunks, self.settings),  # type: ignore[arg-type]
            tenders=self.tenders,  # type: ignore[arg-type]
            documents=self.documents,  # type: ignore[arg-type]
            pages=self.pages,  # type: ignore[arg-type]
            chunks=self.chunks,  # type: ignore[arg-type]
        )

    def scope(self) -> list[str]:
        return [self.tender.id]


def _answer(
    claims: list[dict[str, Any]], found: bool = True, note: str | None = None
) -> dict[str, Any]:
    return {"found": found, "claims": claims, "not_found_note": note}


def _passage_ref(call: dict[str, Any], needle: str) -> str:
    """The id (S1, S2...) of the passage in the prompt that contains the words."""
    marks = list(re.finditer(r"^\[(S\d+)\] ", call["user"], flags=re.MULTILINE))
    for index, mark in enumerate(marks):
        end = marks[index + 1].start() if index + 1 < len(marks) else len(call["user"])
        if needle in call["user"][mark.start() : end]:
            return mark.group(1)
    raise AssertionError(f"no passage with {needle!r}")


def _by_prompt(claims_for: Any):
    """A scripted reply built from the passage ids that really appear in the prompt."""

    def build(_system: str, user: str) -> dict[str, Any]:
        return claims_for({"user": user})

    return build


# ----------------------------------------------------------------------------- fusion and retrieval


def _hit(chunk_id: str, score: float = 0.0) -> ChunkHit:
    return ChunkHit(
        id=chunk_id,
        tender_id="t",
        doc_id="d",
        doc_kind=DocumentKind.RFP,
        doc_label="RFP",
        chunk_index=0,
        page_start=1,
        page_end=1,
        text=f"text {chunk_id}",
        score=score,
    )


def test_rank_fusion_rewards_a_passage_found_by_both_searches():
    vector = [_hit("a"), _hit("b"), _hit("c")]
    text = [_hit("c"), _hit("a"), _hit("d")]
    fused = fuse_rankings([vector, text], limit=3)
    assert [h.id for h in fused] == ["a", "c", "b"]
    assert fused[0].score == pytest.approx(1 / 61 + 1 / 62)
    assert fuse_rankings([vector], limit=2)[1].id == "b"
    assert fuse_rankings([], limit=3) == []


def test_rank_fusion_breaks_ties_the_same_way_every_time():
    fused = fuse_rankings([[_hit("x")], [_hit("y")]], limit=2)
    assert [h.id for h in fused] == ["x", "y"]


async def test_retriever_uses_both_searches_and_survives_a_failing_vector_index():
    env = Env()
    retriever = Retriever(env.chunks, env.settings)  # type: ignore[arg-type]
    both = await retriever.search("bid due date", None)
    assert both.vector_used and both.text_used and both.hits

    env.chunks.vector_error = OperationFailure("index is not ready")
    degraded = await retriever.search("bid due date", None)
    assert degraded.vector_used is False and degraded.text_used is True
    assert "OperationFailure" in degraded.vector_error and degraded.hits

    env.chunks.text_error = OperationFailure("no text index")
    with pytest.raises(ServiceUnavailableError):
        await retriever.search("bid due date", None)


async def test_retriever_stays_inside_the_requested_tenders():
    env = Env()
    result = await Retriever(env.chunks, env.settings).search("bid security", [env.other.id])  # type: ignore[arg-type]
    assert {h.tender_id for h in result.hits} == {env.other.id}


# ----------------------------------------------------------------------------- asking


async def test_an_answer_carries_a_verified_quote_with_its_document_and_page():
    def reply(call):
        ref = _passage_ref(call, "Bid Security (in Rs)")
        return _answer(
            [
                {
                    "text": "The bid security is Rs 35,67,51,000.",
                    "evidence": [ev(ref, "Bid Security (in Rs) 35,67,51,000")],
                }
            ]
        )

    env = Env(FakeLlm({"ask": [_by_prompt(reply)]}))
    answer = await env.service.ask("What is the bid security?", env.scope())
    assert answer.found is True and answer.dropped_claims == 0
    assert answer.answer_markdown == "The bid security is Rs 35,67,51,000. [1]"
    (citation,) = answer.citations
    assert (citation.doc_label, citation.page, citation.verification) == ("RFP", 3, "ok")
    assert citation.url == env.rfp.url and citation.tender_id == env.tender.id
    assert answer.claims[0].needs_check is False
    assert any(p.cited for p in answer.passages) and answer.model == "fake-kimi"
    assert env.llm.calls[0]["effort"] == "low"


async def test_corrigenda_of_a_single_tender_are_always_given_to_the_model():
    env = Env(FakeLlm({"ask": [_answer([], found=False, note="Not in the passages.")]}))
    await env.service.ask("Who is the project manager?", env.scope())  # matches no passage words
    prompt = env.llm.calls[0]["user"]
    assert "Corrigendum No. 4" in prompt and "extended from 25.11.2026" in prompt


async def test_the_page_is_corrected_when_the_quote_is_on_another_page_of_the_window():
    def reply(call):
        ref = _passage_ref(call, "Net worth of the bidder")
        return _answer(
            [
                {
                    "text": "Net worth must be Rs 356.75 crore.",
                    "evidence": [ev(ref, "Bid Security (in Rs) 35,67,51,000")],
                }
            ]
        )

    env = Env(FakeLlm({"ask": [_by_prompt(reply)]}))
    answer = await env.service.ask("net worth requirement", env.scope())
    # the quote exists on page 3 although the model named the passage that holds pages 1-3
    assert answer.found and answer.citations[0].page == 3


async def test_a_quote_credited_to_the_wrong_passage_is_found_in_the_right_one():
    def reply(call):
        wrong = _passage_ref(call, "INSTRUCTIONS TO BIDDERS") if "[S1]" in call["user"] else "S1"
        return _answer(
            [
                {
                    "text": "The bid is due on 10 Dec 2026.",
                    "evidence": [
                        ev(
                            wrong,
                            "extended from 25.11.2026, up to 1100 Hrs to 10.12.2026, up to 1100 Hrs",
                        )
                    ],
                }
            ]
        )

    env = Env(FakeLlm({"ask": [_by_prompt(reply)]}))
    answer = await env.service.ask("When is the bid due?", env.scope())
    assert answer.found and answer.citations[0].doc_label == "Corrigendum No. 4"
    assert answer.claims[0].needs_check is False


async def test_a_claim_with_an_invented_quote_is_dropped_and_the_rest_stays():
    def reply(call):
        ref = _passage_ref(call, "Bid Security (in Rs)")
        return _answer(
            [
                {
                    "text": "The bid security is Rs 35,67,51,000.",
                    "evidence": [ev(ref, "Bid Security (in Rs) 35,67,51,000")],
                },
                {
                    "text": "Liquidated damages are 0.1 percent a day.",
                    "evidence": [
                        ev(ref, "Liquidated damages shall be levied at 0.1 percent per day")
                    ],
                },
            ]
        )

    env = Env(FakeLlm({"ask": [_by_prompt(reply), _answer([])]}))  # the repair returns nothing
    answer = await env.service.ask("bid security and damages", env.scope())
    assert [c.text for c in answer.claims] == ["The bid security is Rs 35,67,51,000."]
    assert answer.dropped_claims == 1 and len(env.llm.calls_for("ask-repair")) == 1
    assert "Liquidated" not in answer.answer_markdown


async def test_one_repair_call_can_recover_a_claim_whose_quote_was_slightly_off():
    def first(call):
        ref = _passage_ref(call, "Bid Security (in Rs)")
        return _answer(
            [
                {
                    "text": "The bid security is Rs 35,67,51,000.",
                    "evidence": [ev(ref, "The bid security shall be 35,67,51,000 rupees")],
                }
            ]
        )

    def repair(call):
        assert (
            "Claims to check" in call["user"]
            and "The bid security is Rs 35,67,51,000." in call["user"]
        )
        ref = _passage_ref(call, "Bid Security (in Rs)")
        return _answer(
            [
                {
                    "text": "The bid security is Rs 35,67,51,000.",
                    "evidence": [ev(ref, "Bid Security (in Rs) 35,67,51,000")],
                }
            ]
        )

    env = Env(FakeLlm({"ask": [_by_prompt(first), _by_prompt(repair)]}))
    answer = await env.service.ask("bid security", env.scope())
    assert answer.found and answer.dropped_claims == 0
    assert len(env.llm.calls) == 2
    assert answer.usage["calls"] == 2


async def test_when_no_quote_can_be_verified_nothing_is_shown_as_an_answer():
    bad = _answer(
        [
            {
                "text": "The bid security is 5 percent.",
                "evidence": [ev("S1", "five percent of the estimated cost is the security")],
            }
        ]
    )
    env = Env(FakeLlm({"ask": [bad, bad]}))
    answer = await env.service.ask("bid security", env.scope())
    assert answer.found is False and answer.claims == [] and answer.citations == []
    assert answer.dropped_claims == 1 and "could not confirm" in answer.answer_markdown


async def test_a_model_that_says_not_found_is_reported_as_such():
    env = Env(
        FakeLlm(
            {"ask": [_answer([], found=False, note="The passages do not mention a site visit.")]}
        )
    )
    answer = await env.service.ask("Is a site visit mandatory?", env.scope())
    assert answer.found is False
    assert answer.answer_markdown == "The passages do not mention a site visit."
    assert len(env.llm.calls) == 1  # nothing to repair


async def test_a_figure_that_is_not_in_the_quote_is_flagged_for_checking():
    def reply(call):
        ref = _passage_ref(call, "Bid Security (in Rs)")
        return _answer(
            [
                {
                    "text": "The bid security is Rs 45,00,000.",
                    "evidence": [ev(ref, "Bid Security (in Rs) 35,67,51,000")],
                }
            ]
        )

    env = Env(FakeLlm({"ask": [_by_prompt(reply)]}))
    answer = await env.service.ask("bid security", env.scope())
    claim = answer.claims[0]
    assert claim.needs_check is True and "4,500,000" in claim.check_notes[0]
    assert "check this figure" in answer.answer_markdown


async def test_several_claims_become_a_list_with_numbered_citations():
    def reply(call):
        a = _passage_ref(call, "Bid Security (in Rs)")
        b = _passage_ref(call, "Net worth of the bidder")
        return _answer(
            [
                {
                    "text": "Bid security is Rs 35,67,51,000.",
                    "evidence": [ev(a, "Bid Security (in Rs) 35,67,51,000")],
                },
                {
                    "text": "Net worth must be at least Rs 356.75 crore.",
                    "evidence": [
                        ev(b, "Net worth of the bidder shall be at least Rs 356.75 crore")
                    ],
                },
                {
                    "text": "Both are in the RFP.",
                    "evidence": [
                        ev(a, "Bid Security (in Rs) 35,67,51,000"),
                        ev(b, "Net worth of the bidder shall be at least Rs 356.75 crore"),
                    ],
                },
            ]
        )

    env = Env(FakeLlm({"ask": [_by_prompt(reply)]}))
    answer = await env.service.ask("security and net worth", env.scope())
    assert answer.answer_markdown.splitlines() == [
        "- Bid security is Rs 35,67,51,000. [1]",
        "- Net worth must be at least Rs 356.75 crore. [2]",
        "- Both are in the RFP. [1][2]",
    ]
    assert [c.n for c in answer.citations] == [1, 2]


async def test_a_question_across_tenders_names_each_tender_in_the_passages():
    def reply(call):
        assert (
            "Tender: 2026_NHIDC_926049_1" in call["user"]
            and "Tender: 2026_NHIDC_925785_1" in call["user"]
        )
        ref = _passage_ref(call, "Bid security for the bridge")
        return _answer(
            [
                {
                    "text": "The bridge bid security is Rs 2,50,00,000.",
                    "evidence": [ev(ref, "Bid security for the bridge is Rs 2,50,00,000")],
                }
            ]
        )

    env = Env(FakeLlm({"ask": [_by_prompt(reply)]}))
    answer = await env.service.ask("bid security", None)
    assert answer.found and answer.scope_tender_ids == []
    assert answer.citations[0].tender_id == env.other.id
    assert answer.citations[0].tender_label.startswith("2026_NHIDC_926049_1")


async def test_the_answer_still_works_when_only_keyword_search_is_available():
    def reply(call):
        ref = _passage_ref(call, "Bid Security (in Rs)")
        return _answer(
            [
                {
                    "text": "Bid security is Rs 35,67,51,000.",
                    "evidence": [ev(ref, "Bid Security (in Rs) 35,67,51,000")],
                }
            ]
        )

    env = Env(FakeLlm({"ask": [_by_prompt(reply)]}))
    env.chunks.vector_error = OperationFailure("no vector index")
    answer = await env.service.ask("bid security amount", env.scope())
    assert answer.found and answer.vector_search_used is False


async def test_nothing_to_search_gives_a_plain_message_and_no_model_call():
    env = Env()
    answer = await env.service.ask("zzzz qqqq", [env.other.id])
    assert answer.found is False and "No document text" in answer.answer_markdown
    assert env.llm.calls == []


async def test_bad_questions_scopes_and_missing_keys_are_rejected_clearly():
    env = Env()
    with pytest.raises(ValidationAppError):
        await env.service.ask("  ", None)
    with pytest.raises(ValidationAppError, match="longer than"):
        await env.service.ask("x" * 1001, None)
    with pytest.raises(NotFoundError):
        await env.service.ask("bid security", ["tnd_missing"])
    env.llm.configured = False
    with pytest.raises(LlmNotConfiguredError):
        await env.service.ask("bid security", None)
    limited = Env(retrieval_max_scope_tenders=1)
    with pytest.raises(ValidationAppError, match="At most 1"):
        await limited.service.ask("bid security", [limited.tender.id, limited.other.id])


async def test_a_failing_repair_call_keeps_the_verified_claims():
    def first(call):
        ref = _passage_ref(call, "Bid Security (in Rs)")
        return _answer(
            [
                {
                    "text": "Bid security is Rs 35,67,51,000.",
                    "evidence": [ev(ref, "Bid Security (in Rs) 35,67,51,000")],
                },
                {
                    "text": "A made up claim.",
                    "evidence": [ev(ref, "completely invented sentence from nowhere")],
                },
            ]
        )

    env = Env(FakeLlm({"ask": [_by_prompt(first), LlmError("repair failed")]}))
    answer = await env.service.ask("bid security", env.scope())
    assert len(answer.claims) == 1 and answer.dropped_claims == 1


# ----------------------------------------------------------------------------- search only


async def test_search_returns_passages_without_calling_the_model():
    env = Env()
    result = await env.service.search("last date of request for bid document", env.scope())
    assert result.passages and result.vector_search_used and result.keyword_search_used
    assert result.passages[0].ref == "S1" and result.passages[0].tender_label.startswith(
        "2026_NHIDC_925785_1"
    )
    assert any("BID Due Date" in p.text for p in result.passages)
    assert env.llm.calls == []
    with pytest.raises(ValidationAppError):
        await env.service.search("a", None)


# ----------------------------------------------------------------------------- helpers


def test_parse_source_ref():
    assert [parse_source_ref(v) for v in ("S3", "[S3]", "s 12", "7", "", "none")] == [
        3,
        3,
        12,
        7,
        None,
        None,
    ]


def test_claim_checks_compare_numbers_and_dates_with_the_quote_after_unit_changes():
    quote = ["Net worth shall be at least Rs 356.75 crore. Bid due 10.12.2026"]
    assert claim_support_issues("Net worth is at least Rs 356.75 crore.", quote) == []
    assert (
        claim_support_issues("The net worth is Rs 3,567,500,000.", quote) == []
    )  # same amount in rupees
    assert claim_support_issues("Bid is due on 10 December 2026.", quote) == []
    assert claim_support_issues("Bid is due on 11 December 2026.", quote)[0].startswith(
        "The date 11 Dec 2026"
    )
    assert "500" in claim_support_issues("The net worth is Rs 500 crore.", quote)[0]
    # clause numbers and years are not figures to verify
    assert (
        claim_support_issues("Under clause 2.12 in 2026 the bid is as stated.", ["clause text"])
        == []
    )


def test_tender_label_is_short_and_starts_with_the_portal_id():
    label = tender_label(make_tender(title="Long title " * 30))
    assert label.startswith("2026_NHIDC_925785_1 Long title") and label.endswith("...")
    assert len(label) < 100
    chunk: TenderChunk | None = None
    assert chunk is None
