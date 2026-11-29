"""Answers a question about one or more tenders, with every claim tied to a verified quote.

The model sees numbered passages and must return claims, each with the passage id and an exact
quote. Each quote is looked up in the stored page text. A claim whose quote cannot be found is
dropped (after one chance to repair it), and the page is corrected when the quote is on a
neighbouring page. Numbers and dates in a claim are also compared with its quotes.
"""

from __future__ import annotations

import asyncio
import logging
import re
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

from pydantic import BaseModel, ConfigDict, field_validator

from bid_setu.brief.verify import (
    QuoteMatch,
    dates_in,
    find_quote,
    normalize_text,
    numbers_in,
    times_in,
    without_times,
)
from bid_setu.core.config import Settings
from bid_setu.core.exceptions import (
    AppError,
    LlmNotConfiguredError,
    NotFoundError,
    ValidationAppError,
)
from bid_setu.db.repositories import (
    ChunkRepository,
    DocumentRepository,
    PageRepository,
    TenderRepository,
)
from bid_setu.domain.documents import ChunkHit, DocumentStatus
from bid_setu.domain.models import DocumentKind, Tender
from bid_setu.llm.client import JsonLlm, LlmUsage
from bid_setu.llm.prompts import ASK_SYSTEM, ask_repair_prompt, ask_user_prompt
from bid_setu.rag.models import AnswerClaim, AskAnswer, Citation, Passage, SearchAnswer
from bid_setu.rag.retrieval import Retriever

logger = logging.getLogger(__name__)

MAX_SCOPE_FOR_ANCHORS = 5
MAX_CORRIGENDA_PER_TENDER = 8
NOTICE_CHUNKS = 2
MAX_ANCHOR_CHUNKS = 16
ASK_MAX_OUTPUT_TOKENS = 8_000
MAX_CLAIMS = 12
MIN_QUESTION_CHARS = 3

_SCALES = (Decimal(1000), Decimal(100_000), Decimal(10_000_000))
_REFERENCE = re.compile(
    r"\b(?:clauses?|sub-clauses?|sections?|paras?|paragraphs?|items?|annexures?|appendix|forms?|"
    r"schedules?|tables?|articles?|rules?|points?|sl\.?\s*no\.?|nos?\.?|chapter)\s*"
    r"[\dA-Za-z().\-/]+",
    re.IGNORECASE,
)
_SOURCE_NUMBER = re.compile(r"(\d+)")
_WORD = re.compile(r"[\w/\-]+")
_EMPTY_NOTES = frozenset({"", "none", "null", "n/a", "na", "-", "no", "nothing"})


def without_identifiers(text: str) -> str:
    """Blank out ids such as NH-244, 2026_NHIDC_925785_1 or GEM/2026/B/8184580.

    The digits in an id are a name, not a figure to compare with the quote. A word counts as an id
    when it joins letters and digits with a hyphen, underscore or slash.
    """

    def blank(match: re.Match[str]) -> str:
        word = match.group(0)
        has_joiner = any(ch in word.strip("-/") for ch in "-_/")
        is_id = has_joiner and any(c.isalpha() for c in word) and any(c.isdigit() for c in word)
        return " " if is_id else word

    return _WORD.sub(blank, text)


# --------------------------------------------------------------------------- model reply shape


class _Loose(BaseModel):
    model_config = ConfigDict(extra="ignore")


class RawEvidence(_Loose):
    source: str = ""
    quote: str = ""

    @field_validator("source", "quote", mode="before")
    @classmethod
    def _text(cls, value: Any) -> Any:
        return "" if value is None else str(value)


class RawClaim(_Loose):
    text: str
    evidence: list[RawEvidence] = []

    @field_validator("evidence", mode="before")
    @classmethod
    def _none_to_list(cls, value: Any) -> Any:
        return [] if value is None else value


class RawAskReply(_Loose):
    found: bool = True
    claims: list[RawClaim] = []
    not_found_note: str | None = None

    @field_validator("claims", mode="before")
    @classmethod
    def _none_to_list(cls, value: Any) -> Any:
        return [] if value is None else value


# --------------------------------------------------------------------------- pure helpers


def parse_source_ref(value: str) -> int | None:
    """'S3', '[S3]', 's 3' or '3' all mean passage number 3."""
    match = _SOURCE_NUMBER.search(value or "")
    return int(match.group(1)) if match else None


def _same_quantity(claimed: Decimal, quoted: Decimal) -> bool:
    """Equal, or equal after a crore, lakh or thousand scale, within a small rounding margin."""
    if claimed == quoted:
        return True
    for scale in _SCALES:
        for left, right in ((claimed * scale, quoted), (claimed, quoted * scale)):
            if right != 0 and abs(left - right) / abs(right) <= Decimal("0.002"):
                return True
    return False


def _format_number(number: Decimal) -> str:
    text = f"{number:,.2f}"
    return text[:-3] if text.endswith(".00") else text


def claim_support_issues(claim_text: str, quotes: list[str]) -> list[str]:
    """Numbers and dates in a claim that the quoted words do not contain (a soft check)."""
    quote_text = " ".join(quotes)
    quote_numbers = numbers_in(quote_text)
    quote_dates = dates_in(quote_text)
    issues: list[str] = []
    for day in sorted(dates_in(claim_text)):
        if day not in quote_dates:
            issues.append(f"The date {day.day} {day:%b %Y} is not in the quoted words.")

    for hour, minute in sorted(times_in(claim_text) - times_in(quote_text)):
        issues.append(f"The time {hour:02d}:{minute:02d} is not in the quoted words.")

    stripped = without_times(_REFERENCE.sub(" ", without_identifiers(claim_text)))
    seen: set[Decimal] = set()
    for number in numbers_in(stripped):
        is_year = number == number.to_integral_value() and 1900 <= number <= 2100
        if number in seen or is_year:
            continue
        seen.add(number)
        if not any(_same_quantity(number, quoted) for quoted in quote_numbers):
            issues.append(f"The figure {_format_number(number)} is not in the quoted words.")
    return issues


def tender_label(tender: Tender) -> str:
    """Short name for a tender in citations: its portal id and the start of its title."""
    title = " ".join(tender.title.split())
    if len(title) > 70:
        title = title[:67].rstrip() + "..."
    return f"{tender.portal_tender_id} {title}".strip() if tender.portal_tender_id else title


@dataclass
class _Located:
    """A quote found on a page of a passage's document."""

    passage: Passage
    match: QuoteMatch
    quote: str


@dataclass
class _VerifiedClaim:
    text: str
    located: list[_Located]
    issues: list[str]


@dataclass
class _Context:
    passages: list[Passage]
    windows: dict[str, dict[int, str]] = field(default_factory=dict)

    def by_number(self) -> dict[int, Passage]:
        return {int(p.ref[1:]): p for p in self.passages}


# --------------------------------------------------------------------------- the service


class AskService:
    """Search and question answering over the stored tender documents."""

    def __init__(
        self,
        *,
        settings: Settings,
        llm: JsonLlm,
        retriever: Retriever,
        tenders: TenderRepository,
        documents: DocumentRepository,
        pages: PageRepository,
        chunks: ChunkRepository,
    ) -> None:
        self._settings = settings
        self._llm = llm
        self._retriever = retriever
        self._tenders = tenders
        self._documents = documents
        self._pages = pages
        self._chunks = chunks

    # ---- scope and passages

    async def _resolve_scope(self, refs: list[str] | None) -> list[Tender]:
        if not refs:
            return []
        unique = list(dict.fromkeys(refs))
        limit = self._settings.retrieval_max_scope_tenders
        if len(unique) > limit:
            raise ValidationAppError(f"At most {limit} tenders can be searched together.")
        found = await asyncio.gather(*(self._tenders.get_by_id(ref) for ref in unique))
        scope: list[Tender] = []
        for ref, tender in zip(unique, found, strict=True):
            if tender is None:
                raise NotFoundError(f"Tender not found: {ref}")
            scope.append(tender)
        return scope

    def _check_question(self, question: str) -> str:
        cleaned = " ".join((question or "").split())
        if len(cleaned) < MIN_QUESTION_CHARS:
            raise ValidationAppError("Please type a question.")
        if len(cleaned) > self._settings.ask_max_question_chars:
            raise ValidationAppError(
                f"The question is longer than {self._settings.ask_max_question_chars} characters."
            )
        return cleaned

    async def _anchor_chunks(self, scope: list[Tender]) -> list[ChunkHit]:
        """Passages given with every question about a small scope: the notice and the corrigenda.

        Search can miss the notice (NIT), where the cost, the bid security and the dates are stated
        in a short table, and a corrigendum changes what the RFP says, so both are always included
        for a question about one or a few tenders.
        """
        if not scope or len(scope) > MAX_SCOPE_FOR_ANCHORS:
            return []
        listings = await asyncio.gather(*(self._documents.list_for_tender(t.id) for t in scope))
        notice_ids: list[str] = []
        corrigendum_ids: list[str] = []
        for records in listings:
            read = [r for r in records if r.status == DocumentStatus.CHUNKED]
            notice_ids.extend(r.id for r in read if r.kind == DocumentKind.NIT)
            corrigenda = [r for r in read if r.kind == DocumentKind.CORRIGENDUM]
            corrigenda.sort(key=lambda r: (r.corrigendum_no or 0, r.order_index))
            corrigendum_ids.extend(r.id for r in corrigenda[-MAX_CORRIGENDA_PER_TENDER:])
        notices, corrigenda_chunks = await asyncio.gather(
            self._chunks.first_chunks(notice_ids, per_document=NOTICE_CHUNKS),
            self._chunks.first_chunks(corrigendum_ids, per_document=1),
        )
        return [*notices, *corrigenda_chunks][:MAX_ANCHOR_CHUNKS]

    async def _labels_for(self, tender_ids: set[str], known: list[Tender]) -> dict[str, str]:
        labels = {t.id: tender_label(t) for t in known}
        missing = [tid for tid in tender_ids if tid not in labels]
        fetched = await asyncio.gather(*(self._tenders.get_by_id(tid) for tid in missing))
        for tid, tender in zip(missing, fetched, strict=True):
            labels[tid] = tender_label(tender) if tender else tid
        return labels

    @staticmethod
    def _passage(ref: str, hit: ChunkHit, label: str) -> Passage:
        return Passage(
            ref=ref,
            chunk_id=hit.id,
            tender_id=hit.tender_id,
            tender_label=label,
            doc_id=hit.doc_id,
            doc_label=hit.doc_label,
            doc_kind=hit.doc_kind,
            page_start=hit.page_start,
            page_end=hit.page_end,
            heading=hit.heading,
            text=hit.text,
            from_ocr=hit.from_ocr,
            score=hit.score,
        )

    # ---- search only

    async def search(
        self,
        query: str,
        tender_refs: list[str] | None = None,
        *,
        top_k: int | None = None,
    ) -> SearchAnswer:
        """Passages that match the query (no language model involved)."""
        cleaned = self._check_question(query)
        scope = await self._resolve_scope(tender_refs)
        result = await self._retriever.search(cleaned, [t.id for t in scope] or None, top_k=top_k)
        labels = await self._labels_for({h.tender_id for h in result.hits}, scope)
        passages = [
            self._passage(f"S{i}", hit, labels[hit.tender_id])
            for i, hit in enumerate(result.hits, start=1)
        ]
        return SearchAnswer(
            query=cleaned,
            passages=passages,
            vector_search_used=result.vector_used,
            keyword_search_used=result.text_used,
            scope_tender_ids=[t.id for t in scope],
        )

    # ---- ask

    async def ask(self, question: str, tender_refs: list[str] | None = None) -> AskAnswer:
        """Answer the question from the documents, with verified citations."""
        cleaned = self._check_question(question)
        if not self._llm.configured:
            raise LlmNotConfiguredError(
                "The language model is not configured. Set AWS_BEARER_TOKEN_BEDROCK in .env."
            )
        scope = await self._resolve_scope(tender_refs)

        retrieved, extra = await asyncio.gather(
            self._retriever.search(cleaned, [t.id for t in scope] or None),
            self._anchor_chunks(scope),
        )
        hits = list(retrieved.hits)
        seen = {hit.id for hit in hits}
        hits.extend(hit for hit in extra if hit.id not in seen)
        if not hits:
            return AskAnswer(
                question=cleaned,
                found=False,
                answer_markdown=(
                    "No document text is available to answer this. "
                    "The tender's documents may not have been read yet."
                ),
                not_found_note="No passages were found.",
                scope_tender_ids=[t.id for t in scope],
                vector_search_used=retrieved.vector_used,
                model=self._llm.model,
            )

        labels = await self._labels_for({h.tender_id for h in hits}, scope)
        passages = [
            self._passage(f"S{i}", hit, labels[hit.tender_id])
            for i, hit in enumerate(hits, start=1)
        ]
        context = _Context(passages=passages)
        prompt_text = self._passages_text(passages)
        single_tender = len({p.tender_id for p in passages}) == 1

        usage = LlmUsage()
        first = await self._llm.complete_json(
            system=ASK_SYSTEM,
            user=ask_user_prompt(cleaned, prompt_text, single_tender=single_tender),
            schema=RawAskReply,
            effort=self._settings.llm_reasoning_effort,
            max_output_tokens=ASK_MAX_OUTPUT_TOKENS,
            label="ask",
        )
        usage.add(first.usage)
        verified, failed = await self._verify_claims(first.data.claims[:MAX_CLAIMS], context)
        dropped = len(failed)

        if failed:
            try:
                repair = await self._llm.complete_json(
                    system=ASK_SYSTEM,
                    user=ask_repair_prompt(
                        cleaned, prompt_text, [c.text for c in failed], single_tender=single_tender
                    ),
                    schema=RawAskReply,
                    effort=self._settings.llm_reasoning_effort,
                    max_output_tokens=ASK_MAX_OUTPUT_TOKENS,
                    label="ask-repair",
                )
            except AppError as exc:  # the repair is optional; the verified claims still stand
                logger.warning("Repair call failed: %s", exc.message)
            else:
                usage.add(repair.usage)
                fixed, _ = await self._verify_claims(repair.data.claims[:MAX_CLAIMS], context)
                known = {normalize_text(item.text) for item in verified}
                added = [item for item in fixed if normalize_text(item.text) not in known]
                verified.extend(added)
                dropped = max(0, dropped - len(added))

        return await self._compose(
            question=cleaned,
            reply=first.data,
            verified=verified,
            dropped=dropped,
            context=context,
            scope=scope,
            vector_used=retrieved.vector_used,
            usage=usage,
        )

    @staticmethod
    def _passages_text(passages: list[Passage]) -> str:
        blocks: list[str] = []
        for passage in passages:
            pages = (
                f"page {passage.page_start}"
                if passage.page_start == passage.page_end
                else f"pages {passage.page_start}-{passage.page_end}"
            )
            parts = [
                f"Tender: {passage.tender_label}",
                f"Document: {passage.doc_label} [{passage.doc_kind.value}]",
                pages,
            ]
            if passage.heading:
                parts.append(f"Section: {passage.heading}")
            blocks.append(f"[{passage.ref}] " + " | ".join(parts) + f"\n{passage.text}")
        return "\n\n".join(blocks)

    # ---- verification

    async def _window(self, passage: Passage, context: _Context) -> dict[int, str]:
        """Text of the pages a passage covers, with one page of margin on each side."""
        cached = context.windows.get(passage.chunk_id)
        if cached is not None:
            return cached
        numbers = range(max(1, passage.page_start - 1), passage.page_end + 2)
        stored = await self._pages.get_pages(passage.doc_id, numbers)
        window = {n: page.text for n, page in stored.items() if page.text.strip()}
        if not window:
            window = {passage.page_start: passage.text}
        context.windows[passage.chunk_id] = window
        return window

    async def _check_in(self, quote: str, passage: Passage, context: _Context) -> _Located | None:
        window = await self._window(passage, context)
        match = find_quote(quote, window, preferred_page=passage.page_start)
        if match.found and match.page is not None:
            return _Located(passage=passage, match=match, quote=" ".join(quote.split()))
        return None

    async def _locate(
        self, quote: str, named: Passage | None, context: _Context
    ) -> _Located | None:
        """Find the quote in the named passage, then in the others (the model may mislabel).

        The other passages are first screened against the text already in memory, so the
        database is read only for a passage that really contains the quote.
        """
        if named is not None:
            found = await self._check_in(quote, named, context)
            if found is not None:
                return found
        for passage in context.passages:
            if passage is named:
                continue
            if find_quote(quote, {passage.page_start: passage.text}).found:
                found = await self._check_in(quote, passage, context)
                if found is not None:
                    return found
        return None

    async def _verify_claims(
        self,
        claims: list[RawClaim],
        context: _Context,
    ) -> tuple[list[_VerifiedClaim], list[RawClaim]]:
        verified: list[_VerifiedClaim] = []
        failed: list[RawClaim] = []
        numbered = context.by_number()
        for claim in claims:
            text = claim.text.strip()
            if not text:
                continue
            located: list[_Located] = []
            for evidence in claim.evidence[:2]:
                number = parse_source_ref(evidence.source)
                found = await self._locate(
                    evidence.quote, numbered.get(number) if number is not None else None, context
                )
                if found is not None:
                    located.append(found)
            if not located:
                failed.append(claim)
                continue
            issues = claim_support_issues(text, [item.quote for item in located])
            verified.append(_VerifiedClaim(text=text, located=located, issues=issues))
        return verified, failed

    # ---- composing the answer

    async def _urls_for(self, doc_ids: set[str]) -> dict[str, str]:
        records = await asyncio.gather(*(self._documents.get(doc_id) for doc_id in doc_ids))
        return {doc_id: r.url for doc_id, r in zip(doc_ids, records, strict=True) if r is not None}

    async def _compose(
        self,
        *,
        question: str,
        reply: RawAskReply,
        verified: list[_VerifiedClaim],
        dropped: int,
        context: _Context,
        scope: list[Tender],
        vector_used: bool,
        usage: LlmUsage,
    ) -> AskAnswer:
        urls = await self._urls_for({item.passage.doc_id for v in verified for item in v.located})
        citations: list[Citation] = []
        index: dict[tuple[str, int, str], int] = {}
        claims: list[AnswerClaim] = []
        cited_refs: set[str] = set()
        for claim in verified:
            numbers: list[int] = []
            for item in claim.located:
                passage = item.passage
                page = item.match.page if item.match.page is not None else passage.page_start
                key = (passage.doc_id, page, normalize_text(item.quote)[:80])
                if key not in index:
                    index[key] = len(citations) + 1
                    citations.append(
                        Citation(
                            n=index[key],
                            tender_id=passage.tender_id,
                            tender_label=passage.tender_label,
                            doc_id=passage.doc_id,
                            doc_label=passage.doc_label,
                            doc_kind=passage.doc_kind,
                            page=page,
                            quote=item.quote,
                            url=urls.get(passage.doc_id),
                            from_ocr=passage.from_ocr,
                            verification=self._verification_label(item.match, passage),
                        )
                    )
                if index[key] not in numbers:
                    numbers.append(index[key])
                cited_refs.add(passage.ref)
            claims.append(
                AnswerClaim(
                    text=claim.text,
                    citations=numbers,
                    needs_check=bool(claim.issues),
                    check_notes=claim.issues,
                )
            )

        for passage in context.passages:
            passage.cited = passage.ref in cited_refs

        found = bool(claims)
        if found:
            note = self._partial_note(reply)
            markdown = self._markdown(claims)
            if note:
                markdown += f"\n\n_Not found in the documents: {note}_"
        else:
            note = self._not_found_note(reply, dropped)
            markdown = note or ""
        return AskAnswer(
            question=question,
            found=found,
            answer_markdown=markdown,
            claims=claims,
            citations=citations,
            not_found_note=note,
            dropped_claims=dropped,
            passages=context.passages,
            scope_tender_ids=[t.id for t in scope],
            vector_search_used=vector_used,
            model=self._llm.model,
            usage=usage.as_dict(),
        )

    @staticmethod
    def _verification_label(match: QuoteMatch, passage: Passage) -> str:
        if not match.exact:
            return "ok_fuzzy"
        if match.page is not None and not passage.page_start <= match.page <= passage.page_end:
            return "ok_page_corrected"
        return "ok"

    @staticmethod
    def _partial_note(reply: RawAskReply) -> str | None:
        """What the model says it could not find, when it answered only part of the question."""
        note = (reply.not_found_note or "").strip()
        return None if note.casefold().rstrip(".") in _EMPTY_NOTES else note

    @staticmethod
    def _not_found_note(reply: RawAskReply, dropped: int) -> str:
        if dropped:
            return (
                "I could not confirm an answer: the quotes the model gave were not found in the "
                "documents, so nothing is shown. Try rewording the question."
            )
        if reply.not_found_note and reply.not_found_note.strip():
            return reply.not_found_note.strip()
        return "The documents do not answer this question."

    @staticmethod
    def _markdown(claims: list[AnswerClaim]) -> str:
        def line(claim: AnswerClaim) -> str:
            marks = "".join(f"[{n}]" for n in claim.citations)
            warning = (
                " _(check this figure or date against the quote)_" if claim.needs_check else ""
            )
            return f"{claim.text} {marks}{warning}".strip()

        if len(claims) == 1:
            return line(claims[0])
        return "\n".join(f"- {line(claim)}" for claim in claims)
