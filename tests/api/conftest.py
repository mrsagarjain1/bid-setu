"""Fixtures for the AI endpoints: real services wired to in-memory repositories and a fake model."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
from httpx import ASGITransport, AsyncClient
from pydantic import SecretStr

from bid_setu.api.deps import (
    get_app_settings,
    get_ask_service,
    get_brief_service,
    get_db_manager,
    get_ingest_runs_repo,
    get_ingest_service,
    get_insights_service,
    get_tender_repo,
)
from bid_setu.app import create_app
from bid_setu.brief.service import BriefService
from bid_setu.core.config import Settings
from bid_setu.ingest.service import IngestService, build_chunks
from bid_setu.rag.ask import AskService
from bid_setu.rag.retrieval import Retriever
from bid_setu.services.insights_service import InsightsService
from fakes import (
    FakeHttp,
    FakeLlm,
    FakeOcr,
    InMemoryBriefs,
    InMemoryChunks,
    InMemoryDocuments,
    InMemoryIngestRuns,
    InMemoryPages,
    InMemoryTenders,
    make_text_pdf,
)
from gold_docs import NIT_PAGES, RFP_PAGES, build_gold_records, core_reply, corrigenda_reply

API_KEY = {"X-API-Key": "test-secret-key"}


@dataclass
class AiEnv:
    client: AsyncClient
    tender: Any
    llm: FakeLlm
    tenders: InMemoryTenders
    documents: InMemoryDocuments
    pages: InMemoryPages
    chunks: InMemoryChunks
    briefs: InMemoryBriefs
    runs: InMemoryIngestRuns
    ingest: IngestService
    settings: Settings
    http: FakeHttp


class _Health:
    async def ping(self) -> bool:
        return True


async def _build(tmp_path: Path, *, read_documents: bool, llm_key: bool) -> tuple[AiEnv, Any]:
    settings = Settings(
        app_env="test",
        mongodb_uri=SecretStr("mongodb://localhost:27017"),
        mongodb_db="pnc_test",
        admin_api_key=SecretStr("test-secret-key"),
        aws_bearer_token_bedrock=SecretStr("test-token") if llm_key else None,
        data_dir=tmp_path / "data",
        _env_file=None,
    )
    tender, records, pages = build_gold_records()
    tenders = InMemoryTenders([tender])
    documents, page_store, chunks = InMemoryDocuments(), InMemoryPages(), InMemoryChunks()
    briefs, runs = InMemoryBriefs(), InMemoryIngestRuns()
    if read_documents:
        documents.items = {r.id: r for r in records}
        page_store.add(pages)
        for record in records:
            record_pages = [p for p in pages if p.doc_id == record.id]
            for chunk in build_chunks(
                tender, record, record_pages, max_words=500, overlap_words=100, batch_id="b1"
            ):
                chunks.items[chunk.id] = chunk

    llm = FakeLlm(
        {
            "brief-core": [core_reply(), core_reply(), core_reply()],
            "brief-corrigenda": [corrigenda_reply(), corrigenda_reply(), corrigenda_reply()],
            "ask": [],
        }
    )
    llm.configured = llm_key
    brief_service = BriefService(
        settings=settings,
        llm=llm,
        tenders=tenders,  # type: ignore[arg-type]
        documents=documents,  # type: ignore[arg-type]
        pages=page_store,  # type: ignore[arg-type]
        briefs=briefs,  # type: ignore[arg-type]
    )
    insights = InsightsService(
        tenders=tenders,  # type: ignore[arg-type]
        documents=documents,  # type: ignore[arg-type]
        pages=page_store,  # type: ignore[arg-type]
        briefs=brief_service,
        data_dir=settings.data_dir,
    )
    ask_service = AskService(
        settings=settings,
        llm=llm,
        retriever=Retriever(chunks, settings),  # type: ignore[arg-type]
        tenders=tenders,  # type: ignore[arg-type]
        documents=documents,  # type: ignore[arg-type]
        pages=page_store,  # type: ignore[arg-type]
        chunks=chunks,  # type: ignore[arg-type]
    )
    files = {d.url: make_text_pdf(NIT_PAGES) for d in tender.documents}
    http = FakeHttp(files)
    ingest = IngestService(
        settings=settings,
        tenders=tenders,  # type: ignore[arg-type]
        documents=documents,  # type: ignore[arg-type]
        pages=page_store,  # type: ignore[arg-type]
        chunks=chunks,  # type: ignore[arg-type]
        runs=runs,  # type: ignore[arg-type]
        ocr=FakeOcr(),  # type: ignore[arg-type]
        brief_service=None,
        http_factory=lambda _settings: http,  # type: ignore[arg-type,return-value]
    )

    app = create_app(settings, connect_db=False)
    app.dependency_overrides[get_app_settings] = lambda: settings
    app.dependency_overrides[get_db_manager] = lambda: _Health()
    app.dependency_overrides[get_insights_service] = lambda: insights
    app.dependency_overrides[get_brief_service] = lambda: brief_service
    app.dependency_overrides[get_ask_service] = lambda: ask_service
    app.dependency_overrides[get_ingest_service] = lambda: ingest
    app.dependency_overrides[get_ingest_runs_repo] = lambda: runs
    app.dependency_overrides[get_tender_repo] = lambda: tenders

    client = AsyncClient(transport=ASGITransport(app=app), base_url="http://testserver")
    env = AiEnv(
        client=client,
        tender=tender,
        llm=llm,
        tenders=tenders,
        documents=documents,
        pages=page_store,
        chunks=chunks,
        briefs=briefs,
        runs=runs,
        ingest=ingest,
        settings=settings,
        http=http,
    )
    return env, app


@pytest.fixture()
async def ai(tmp_path: Path):
    """Documents already read, model configured."""
    env, _ = await _build(tmp_path, read_documents=True, llm_key=True)
    async with env.client:
        yield env


@pytest.fixture()
async def ai_unread(tmp_path: Path):
    """The tender is known but its documents have not been read yet."""
    env, _ = await _build(tmp_path, read_documents=False, llm_key=True)
    async with env.client:
        yield env


@pytest.fixture()
async def ai_no_key(tmp_path: Path):
    """Documents read, but no Bedrock key configured."""
    env, _ = await _build(tmp_path, read_documents=True, llm_key=False)
    async with env.client:
        yield env


__all__ = ["API_KEY", "RFP_PAGES", "AiEnv"]
