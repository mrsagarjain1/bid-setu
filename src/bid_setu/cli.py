"""Command line tools: API server, scraper (`bid-setu-scrape`) and document reader (`bid-setu-ingest`)."""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from collections.abc import Coroutine
from typing import Any

import uvicorn
from pymongo.errors import ConnectionFailure

from bid_setu.bootstrap import Services, build_services
from bid_setu.core.config import Settings, get_settings
from bid_setu.core.exceptions import AppError
from bid_setu.core.logging import configure_logging
from bid_setu.db.client import DatabaseManager
from bid_setu.db.indexes import ensure_indexes, ensure_search_indexes, wait_until_queryable
from bid_setu.domain.documents import IngestRun, IngestRunStatus
from bid_setu.domain.models import SourceId
from bid_setu.ingest.service import pick_tender_ids

DEFAULT_INGEST_AFTER_SCRAPE = 25

DATABASE_DOWN_HELP = (
    "Cannot reach MongoDB. If you use Atlas, add your current IP address under "
    "Security > Network Access (the error TLSV1_ALERT_INTERNAL_ERROR means the IP is not allowed), "
    "and check MONGODB_URI in .env."
)


def _run(main: Coroutine[Any, Any, int]) -> int:
    """Run a command; a database that cannot be reached gets a plain message, not a traceback."""
    try:
        return asyncio.run(main)
    except ConnectionFailure as exc:
        print(f"Error: {DATABASE_DOWN_HELP}\n({type(exc).__name__})", file=sys.stderr)
        return 3


def run_api() -> None:
    """Start the FastAPI server with uvicorn."""
    settings = get_settings()
    parser = argparse.ArgumentParser(description="Run the bid-setu FastAPI server.")
    parser.add_argument("--host", default=settings.api_host)
    parser.add_argument("--port", type=int, default=settings.api_port)
    parser.add_argument("--reload", action="store_true", help="Enable auto-reload for development.")
    args = parser.parse_args()

    uvicorn.run(
        "bid_setu.main:app",
        host=args.host,
        port=args.port,
        reload=args.reload,
        log_level=settings.log_level.lower(),
    )


def _print_run(run: IngestRun) -> None:
    summary = run.model_dump(mode="json", exclude={"tender_ids"})
    print(json.dumps(summary, indent=2))


async def _prepare_indexes(db, *, wait: bool) -> None:
    await ensure_indexes(db)
    state = await ensure_search_indexes(db)
    print(f"Vector search index: {state}", file=sys.stderr)
    if wait and state != "unsupported":
        print("Waiting for the vector index to be ready (up to 5 minutes)...", file=sys.stderr)
        ready = await wait_until_queryable(db, timeout_seconds=300)
        print(f"Vector index ready: {ready}", file=sys.stderr)


async def _ingest(
    services: Services,
    settings: Settings,
    *,
    tender_ids: list[str],
    force: bool,
    make_briefs: bool,
) -> int:
    if not tender_ids:
        print("No tenders to read.", file=sys.stderr)
        return 0
    if make_briefs and not settings.llm_configured:
        print(
            "AWS_BEARER_TOKEN_BEDROCK is not set, so briefs will be skipped. "
            "Documents are still read and searchable.",
            file=sys.stderr,
        )
    print(f"Reading the documents of {len(tender_ids)} tender(s)...", file=sys.stderr)
    run = await services.ingest_service.run(tender_ids, force=force, make_briefs=make_briefs)
    _print_run(run)
    return 0 if run.status == IngestRunStatus.COMPLETED else 1


async def _async_scrape(
    source: str,
    max_pages: int | None,
    no_details: bool,
    ingest: bool,
    ingest_limit: int,
    no_brief: bool,
) -> int:
    settings = get_settings()
    configure_logging(settings.log_level)

    db_manager = DatabaseManager(settings)
    db = await db_manager.connect()
    services: Services | None = None
    try:
        await ensure_indexes(db)
        services = build_services(settings, db)
        orchestrator = services.orchestrator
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
        code = 0 if all(r.status.value == "completed" for r in runs) else 1
        if ingest:
            await _prepare_indexes(db, wait=False)
            ids = await services.tenders.list_ids_for_ingest(limit=ingest_limit)
            code = max(
                code,
                await _ingest(
                    services, settings, tender_ids=ids, force=False, make_briefs=not no_brief
                ),
            )
        return code
    finally:
        if services is not None:
            await services.llm.aclose()
        await db_manager.close()


def run_scrape() -> None:
    """Run one or all enabled government portal scrapers from the command line."""
    parser = argparse.ArgumentParser(description="Run bid-setu tender scrapers.")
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
    parser.add_argument(
        "--ingest",
        action="store_true",
        help="After scraping, read the documents of the active tenders closing soonest.",
    )
    parser.add_argument(
        "--ingest-limit",
        type=int,
        default=DEFAULT_INGEST_AFTER_SCRAPE,
        help=f"How many tenders --ingest reads (default {DEFAULT_INGEST_AFTER_SCRAPE}).",
    )
    parser.add_argument(
        "--no-brief",
        action="store_true",
        help="With --ingest: read the documents but do not make briefs (no model cost).",
    )
    args = parser.parse_args()
    raise SystemExit(
        _run(
            _async_scrape(
                args.source,
                args.max_pages,
                args.no_details,
                args.ingest,
                args.ingest_limit,
                args.no_brief,
            )
        )
    )


async def _async_ingest(args: argparse.Namespace) -> int:
    settings = get_settings()
    configure_logging(settings.log_level)

    db_manager = DatabaseManager(settings)
    db = await db_manager.connect()
    services: Services | None = None
    try:
        await _prepare_indexes(db, wait=args.wait_index)
        services = build_services(settings, db)
        ids = await pick_tender_ids(
            services.tenders,
            tender_refs=args.tender_id,
            limit=None if args.all else args.limit,
            status=args.status,
        )
        return await _ingest(
            services,
            settings,
            tender_ids=ids,
            force=args.force,
            make_briefs=not args.no_brief,
        )
    except AppError as exc:
        print(f"Error: {exc.message}", file=sys.stderr)
        return 2
    finally:
        if services is not None:
            await services.llm.aclose()
        await db_manager.close()


def run_ingest() -> None:
    """Read tender documents (download, OCR, chunk) and make briefs."""
    parser = argparse.ArgumentParser(
        description="Read the documents of tenders and make their briefs."
    )
    parser.add_argument(
        "--tender-id",
        action="append",
        help="A tender id or portal tender id. Repeat for several tenders.",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=None,
        help="Read the N active tenders that close soonest.",
    )
    parser.add_argument("--all", action="store_true", help="Read every active tender.")
    parser.add_argument(
        "--status",
        choices=["active", "all"],
        default="active",
        help="With --limit or --all: which tenders to pick (default active).",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="Download and read documents again, and make the briefs again.",
    )
    parser.add_argument(
        "--no-brief",
        action="store_true",
        help="Read the documents but do not make briefs (no model cost).",
    )
    parser.add_argument(
        "--wait-index",
        action="store_true",
        help="Wait until the Atlas vector index is ready (the first run creates it).",
    )
    args = parser.parse_args()
    if not (args.tender_id or args.all or args.limit):
        parser.error("Give --tender-id, --limit N or --all.")
    raise SystemExit(_run(_async_ingest(args)))


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "scrape":
        sys.argv.pop(1)
        run_scrape()
    elif len(sys.argv) > 1 and sys.argv[1] == "ingest":
        sys.argv.pop(1)
        run_ingest()
    else:
        run_api()
