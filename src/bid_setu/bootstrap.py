"""Builds the repositories and services once, for the API and for the command line tools."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from pymongo.asynchronous.database import AsyncDatabase

from bid_setu.brief.service import BriefService
from bid_setu.core.config import Settings
from bid_setu.db.repositories import (
    BriefRepository,
    ChunkRepository,
    DocumentRepository,
    IngestRunRepository,
    PageRepository,
    RawPageRepository,
    ScrapeRunRepository,
    TenderRepository,
)
from bid_setu.ingest.ocr import TesseractOcr
from bid_setu.ingest.service import IngestService
from bid_setu.llm.client import LlmClient
from bid_setu.rag.ask import AskService
from bid_setu.rag.retrieval import Retriever
from bid_setu.scraper.registry import ScraperRegistry
from bid_setu.scraper.runner import ScrapeOrchestrator
from bid_setu.services.insights_service import InsightsService
from bid_setu.services.scrape_service import ScrapeService
from bid_setu.services.tender_service import TenderService


@dataclass
class Services:
    tenders: TenderRepository
    raw_pages: RawPageRepository
    scrape_runs: ScrapeRunRepository
    documents: DocumentRepository
    pages: PageRepository
    chunks: ChunkRepository
    briefs: BriefRepository
    ingest_runs: IngestRunRepository
    registry: ScraperRegistry
    orchestrator: ScrapeOrchestrator
    tender_service: TenderService
    scrape_service: ScrapeService
    llm: LlmClient
    brief_service: BriefService
    ingest_service: IngestService
    insights_service: InsightsService
    ask_service: AskService


def build_services(settings: Settings, db: AsyncDatabase[dict[str, Any]]) -> Services:
    tenders = TenderRepository(db)
    raw_pages = RawPageRepository(db)
    scrape_runs = ScrapeRunRepository(db)
    documents = DocumentRepository(db)
    pages = PageRepository(db)
    chunks = ChunkRepository(db)
    briefs = BriefRepository(db)
    ingest_runs = IngestRunRepository(db)

    registry = ScraperRegistry()
    orchestrator = ScrapeOrchestrator(
        settings=settings,
        registry=registry,
        tenders_repo=tenders,
        raw_pages_repo=raw_pages,
        runs_repo=scrape_runs,
    )
    llm = LlmClient(settings)
    brief_service = BriefService(
        settings=settings,
        llm=llm,
        tenders=tenders,
        documents=documents,
        pages=pages,
        briefs=briefs,
    )
    ocr = TesseractOcr(
        command=settings.tesseract_cmd,
        dpi=settings.ocr_dpi,
        timeout_seconds=settings.ocr_timeout_seconds,
        concurrency=settings.ocr_concurrency,
    )
    ingest_service = IngestService(
        settings=settings,
        tenders=tenders,
        documents=documents,
        pages=pages,
        chunks=chunks,
        runs=ingest_runs,
        ocr=ocr,
        brief_service=brief_service,
    )
    return Services(
        tenders=tenders,
        raw_pages=raw_pages,
        scrape_runs=scrape_runs,
        documents=documents,
        pages=pages,
        chunks=chunks,
        briefs=briefs,
        ingest_runs=ingest_runs,
        registry=registry,
        orchestrator=orchestrator,
        tender_service=TenderService(
            tenders_repo=tenders, runs_repo=scrape_runs, registry=registry
        ),
        scrape_service=ScrapeService(
            orchestrator=orchestrator, runs_repo=scrape_runs, tenders_repo=tenders
        ),
        llm=llm,
        brief_service=brief_service,
        ingest_service=ingest_service,
        insights_service=InsightsService(
            tenders=tenders,
            documents=documents,
            pages=pages,
            briefs=brief_service,
            data_dir=settings.data_dir,
        ),
        ask_service=AskService(
            settings=settings,
            llm=llm,
            retriever=Retriever(chunks, settings),
            tenders=tenders,
            documents=documents,
            pages=pages,
            chunks=chunks,
        ),
    )
