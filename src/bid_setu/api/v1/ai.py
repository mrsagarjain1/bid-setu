"""Tender AI endpoints: brief, timeline, calendar, documents, search and questions.

Reading a stored brief, timeline, calendar or document list is public. Anything that spends model
tokens or embedding queries (making a brief, asking, searching) needs the admin API key.
"""

from __future__ import annotations

import re

from fastapi import APIRouter, Depends, Query
from fastapi import Path as PathParam
from fastapi.responses import FileResponse, Response

from bid_setu.api.deps import (
    get_ask_service,
    get_brief_service,
    get_insights_service,
    require_admin_api_key,
)
from bid_setu.api.schemas.ai import (
    AskRequest,
    BriefGenerateRequest,
    BriefResponse,
    BriefSize,
    DocumentPageResponse,
    DocumentStatusResponse,
    GlobalAskRequest,
    SearchRequest,
    TimelineResponse,
)
from bid_setu.brief.render import trusted_corrigenda, trusted_facts
from bid_setu.brief.service import BriefService
from bid_setu.domain.brief import BriefStatus, TenderBrief
from bid_setu.rag.ask import AskService
from bid_setu.rag.models import AskAnswer, SearchAnswer
from bid_setu.services.insights_service import BriefView, InsightsService

router = APIRouter(tags=["Tender AI"])

_STALE_MESSAGE = (
    "The documents of this tender changed after this brief was made. "
    "Make the brief again to bring it up to date."
)
_NOT_READY_MESSAGE = "The brief for this tender has not been made yet."


def build_brief_response(
    view: BriefView,
    size: BriefSize,
    *,
    include_unverified: bool = False,
) -> BriefResponse:
    """Shape a stored brief for the API. Facts that failed the quote check are left out."""
    brief: TenderBrief | None = view.brief
    if brief is None:
        return BriefResponse(
            tender_id=view.tender.id,
            status=view.status,
            size=size,
            message=_NOT_READY_MESSAGE,
        )
    response = BriefResponse(
        tender_id=view.tender.id,
        status=view.status,
        size=size,
        message=_STALE_MESSAGE if view.status == BriefStatus.STALE else None,
        generated_at=brief.generated_at,
        model=brief.model,
        five_line=brief.five_line,
        facts_total=brief.facts_total,
        facts_verified=brief.facts_verified,
    )
    if size == "five_line":
        return response
    response.one_page_markdown = brief.one_page_markdown
    response.watch_outs = brief.watch_outs
    response.timeline = brief.timeline
    if size == "one_page":
        return response
    response.full_markdown = view.full_markdown
    response.facts = brief.facts if include_unverified else trusted_facts(brief.facts)
    response.corrigenda = (
        brief.corrigenda if include_unverified else trusted_corrigenda(brief.corrigenda)
    )
    response.documents = brief.documents
    return response


@router.get(
    "/tenders/{tender_id}/documents",
    response_model=list[DocumentStatusResponse],
    summary="Documents of a tender and how far reading them has got",
)
async def list_tender_documents(
    tender_id: str,
    service: InsightsService = Depends(get_insights_service),
) -> list[DocumentStatusResponse]:
    tender, records = await service.list_documents(tender_id)
    stored = await service.stored_files(tender, records)
    return [DocumentStatusResponse.from_domain(r, file_available=stored[r.id]) for r in records]


@router.get(
    "/tenders/{tender_id}/documents/{doc_id}/file",
    summary="The stored PDF of a document (for a viewer)",
    response_class=FileResponse,
    responses={200: {"content": {"application/pdf": {}}}},
)
async def get_document_file(
    tender_id: str,
    doc_id: str,
    service: InsightsService = Depends(get_insights_service),
) -> FileResponse:
    """The PDF as downloaded from the portal, shown inline. Byte ranges are supported."""
    stored = await service.get_document_file(tender_id, doc_id)
    stem = re.sub(
        r"[^A-Za-z0-9_.-]+",
        "-",
        f"{stored.tender.portal_tender_id or stored.tender.id}-{stored.record.label}",
    ).strip("-.")
    stem = re.sub(r"\.pdf$", "", stem, flags=re.IGNORECASE)
    return FileResponse(
        stored.path,
        media_type="application/pdf",
        filename=f"{stem[:100]}.pdf",
        content_disposition_type="inline",
    )


@router.get(
    "/tenders/{tender_id}/documents/{doc_id}/pages/{page_no}",
    response_model=DocumentPageResponse,
    summary="The text that was read from one page of a document",
)
async def get_document_page(
    tender_id: str,
    doc_id: str,
    page_no: int = PathParam(ge=1, description="Page number as in a PDF viewer, starting at 1."),
    service: InsightsService = Depends(get_insights_service),
) -> DocumentPageResponse:
    view = await service.get_document_page(tender_id, doc_id, page_no)
    return DocumentPageResponse(
        tender_id=view.tender.id,
        doc_id=view.record.id,
        label=view.record.label,
        kind=view.record.kind,
        page_no=view.page_no,
        page_count=view.record.page_count or view.page_no,
        text=view.text,
        from_ocr=view.from_ocr,
        unread=view.unread,
    )


@router.get(
    "/tenders/{tender_id}/brief",
    response_model=BriefResponse,
    response_model_exclude_none=True,
    summary="Tender brief (AI Summary) in three sizes",
)
async def get_tender_brief(
    tender_id: str,
    size: BriefSize = Query(
        default="one_page",
        description="`five_line` for a card, `one_page` for the detail view, `full` for every section.",
    ),
    include_unverified: bool = Query(
        default=False,
        description="Also return facts whose quote could not be found in the document (full size).",
    ),
    service: InsightsService = Depends(get_insights_service),
) -> BriefResponse:
    view = await service.get_brief(tender_id)
    return build_brief_response(view, size, include_unverified=include_unverified)


@router.post(
    "/tenders/{tender_id}/brief",
    response_model=BriefResponse,
    response_model_exclude_none=True,
    dependencies=[Depends(require_admin_api_key)],
    summary="Make (or refresh) the brief of a tender with the language model",
)
async def generate_tender_brief(
    tender_id: str,
    body: BriefGenerateRequest | None = None,
    brief_service: BriefService = Depends(get_brief_service),
    insights: InsightsService = Depends(get_insights_service),
) -> BriefResponse:
    request = body or BriefGenerateRequest()
    result = await brief_service.generate(tender_id, force=request.force)
    fresh = await insights.get_brief(result.brief.tender_id)
    return build_brief_response(fresh, "full")


@router.get(
    "/tenders/{tender_id}/timeline",
    response_model=TimelineResponse,
    summary="Date timeline of a tender with every corrigendum applied",
)
async def get_tender_timeline(
    tender_id: str,
    service: InsightsService = Depends(get_insights_service),
) -> TimelineResponse:
    view = await service.get_timeline(tender_id)
    message = None
    if view.source == "portal":
        message = (
            "Dates are from the portal page only. Read the documents to add corrigendum "
            "details and exact times."
        )
    elif view.status == BriefStatus.STALE:
        message = _STALE_MESSAGE
    return TimelineResponse(
        tender_id=view.tender.id,
        status=view.status,
        source=view.source,
        message=message,
        timeline=view.timeline,
    )


@router.get(
    "/tenders/{tender_id}/calendar.ics",
    summary="Deadlines of a tender as a calendar file (.ics)",
    responses={200: {"content": {"text/calendar": {}}}},
)
async def get_tender_calendar(
    tender_id: str,
    service: InsightsService = Depends(get_insights_service),
) -> Response:
    calendar = await service.build_calendar(tender_id)
    slug = re.sub(r"[^A-Za-z0-9_.-]+", "-", calendar.tender.portal_tender_id or calendar.tender.id)
    return Response(
        content=calendar.ics,
        media_type="text/calendar; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="bid-setu-{slug}.ics"'},
    )


@router.post(
    "/tenders/{tender_id}/ask",
    response_model=AskAnswer,
    dependencies=[Depends(require_admin_api_key)],
    summary="Ask a question about one tender; every claim is backed by a verified quote",
)
async def ask_about_tender(
    tender_id: str,
    body: AskRequest,
    service: AskService = Depends(get_ask_service),
) -> AskAnswer:
    return await service.ask(body.question, [tender_id])


@router.post(
    "/ask",
    response_model=AskAnswer,
    dependencies=[Depends(require_admin_api_key)],
    summary="Ask a question across several tenders (or all), with verified quotes",
)
async def ask_across_tenders(
    body: GlobalAskRequest,
    service: AskService = Depends(get_ask_service),
) -> AskAnswer:
    return await service.ask(body.question, body.tender_ids)


@router.post(
    "/search",
    response_model=SearchAnswer,
    dependencies=[Depends(require_admin_api_key)],
    summary="Find passages in tender documents (keyword and meaning search, no language model)",
)
async def search_documents(
    body: SearchRequest,
    service: AskService = Depends(get_ask_service),
) -> SearchAnswer:
    return await service.search(body.query, body.tender_ids, top_k=body.top_k)
