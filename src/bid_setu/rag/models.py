"""Models for passages found by search and for answers with their citations."""

from __future__ import annotations

from pydantic import BaseModel, Field

from bid_setu.domain.models import DocumentKind


class Passage(BaseModel):
    """A passage of a tender document, as found by search or given to the model."""

    ref: str
    chunk_id: str
    tender_id: str
    tender_label: str
    doc_id: str
    doc_label: str
    doc_kind: DocumentKind
    page_start: int
    page_end: int
    heading: str | None = None
    text: str
    from_ocr: bool = False
    score: float = 0.0
    cited: bool = False


class Citation(BaseModel):
    """A quote that was found on a page of a tender document."""

    n: int
    tender_id: str
    tender_label: str
    doc_id: str
    doc_label: str
    doc_kind: DocumentKind
    page: int
    quote: str
    url: str | None = None
    from_ocr: bool = False
    verification: str = "ok"


class AnswerClaim(BaseModel):
    text: str
    citations: list[int] = Field(default_factory=list)
    needs_check: bool = False
    check_notes: list[str] = Field(default_factory=list)


class AskAnswer(BaseModel):
    question: str
    found: bool
    answer_markdown: str
    claims: list[AnswerClaim] = Field(default_factory=list)
    citations: list[Citation] = Field(default_factory=list)
    not_found_note: str | None = None
    dropped_claims: int = 0
    passages: list[Passage] = Field(default_factory=list)
    scope_tender_ids: list[str] = Field(default_factory=list)
    vector_search_used: bool = True
    model: str = ""
    usage: dict[str, int] = Field(default_factory=dict)


class SearchAnswer(BaseModel):
    query: str
    passages: list[Passage]
    vector_search_used: bool
    keyword_search_used: bool
    scope_tender_ids: list[str] = Field(default_factory=list)
