"""CLI entry points for running the FastAPI server (`pnc-api`) and scraper (`pnc-scrape`)."""

from __future__ import annotations

import argparse
import asyncio
import json
import sys

import uvicorn

from pnc_bidding.core.config import get_settings
from pnc_bidding.core.logging import configure_logging
from pnc_bidding.db.client import DatabaseManager
from pnc_bidding.db.indexes import ensure_indexes
from pnc_bidding.db.repositories import RawPageRepository, ScrapeRunRepository, TenderRepository
from pnc_bidding.domain.models import SourceId
from pnc_bidding.scraper.registry import ScraperRegistry
from pnc_bidding.scraper.runner import ScrapeOrchestrator


def run_api() -> None:
    """Start the FastAPI server with uvicorn."""
    settings = get_settings()
    parser = argparse.ArgumentParser(description="Run the PNC Bidding AI FastAPI server.")
    parser.add_argument("--host", default=settings.api_host)
    parser.add_argument("--port", type=int, default=settings.api_port)
    parser.add_argument("--reload", action="store_true", help="Enable auto-reload for development.")
    args = parser.parse_args()

    uvicorn.run(
        "pnc_bidding.main:app",
        host=args.host,
        port=args.port,
        reload=args.reload,
        log_level=settings.log_level.lower(),
    )


async def _async_scrape(source: str, max_pages: int | None, no_details: bool) -> int:
    settings = get_settings()
    configure_logging(settings.log_level)

    db_manager = DatabaseManager(settings)
    db = await db_manager.connect()
    try:
        await ensure_indexes(db)
        orchestrator = ScrapeOrchestrator(
            settings=settings,
            registry=ScraperRegistry(),
            tenders_repo=TenderRepository(db),
            raw_pages_repo=RawPageRepository(db),
            runs_repo=ScrapeRunRepository(db),
        )
        fetch_details = not no_details
        if source == "all":
            runs = await orchestrator.run_all_enabled(
                max_pages=max_pages,
                fetch_details=fetch_details,
            )
        else:
            runs = [
                await orchestrator.run_source(
                    SourceId(source),
                    max_pages=max_pages,
                    fetch_details=fetch_details,
                )
            ]

        print(json.dumps([r.model_dump(mode="json") for r in runs], indent=2))
        return 0 if all(r.status.value == "completed" for r in runs) else 1
    finally:
        await db_manager.close()


def run_scrape() -> None:
    """Run one or all enabled government portal scrapers from the command line."""
    parser = argparse.ArgumentParser(description="Run PNC Bidding AI tender scrapers.")
    parser.add_argument(
        "--source",
        default="all",
        choices=["all", *(s.value for s in SourceId)],
        help="Portal source to scrape (default: all enabled sources).",
    )
    parser.add_argument(
        "--max-pages", type=int, default=None, help="Override max pages per source."
    )
    parser.add_argument(
        "--no-details",
        action="store_true",
        help="Skip individual tender detail pages (faster, listing-only).",
    )
    args = parser.parse_args()
    raise SystemExit(asyncio.run(_async_scrape(args.source, args.max_pages, args.no_details)))


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "scrape":
        sys.argv.pop(1)
        run_scrape()
    else:
        run_api()
