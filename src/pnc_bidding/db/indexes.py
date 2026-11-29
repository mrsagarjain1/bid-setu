"""Idempotent MongoDB index definitions for tenders, raw_pages, and scrape_runs."""

from __future__ import annotations

import logging
from typing import Any

from pymongo import ASCENDING, DESCENDING, TEXT, IndexModel
from pymongo.asynchronous.database import AsyncDatabase

logger = logging.getLogger(__name__)

TENDERS_COLLECTION = "tenders"
RAW_PAGES_COLLECTION = "raw_pages"
SCRAPE_RUNS_COLLECTION = "scrape_runs"


async def ensure_indexes(db: AsyncDatabase[dict[str, Any]]) -> None:
    """Create required indexes idempotently on startup or CLI run."""
    tenders = db[TENDERS_COLLECTION]
    await tenders.create_indexes(
        [
            IndexModel(
                [("source", ASCENDING), ("source_key", ASCENDING)],
                name="uq_source_source_key",
                unique=True,
            ),
            IndexModel([("portal_tender_id", ASCENDING)], name="idx_portal_tender_id"),
            IndexModel(
                [("is_road_related", ASCENDING), ("status", ASCENDING), ("closing_at", ASCENDING)],
                name="idx_road_status_closing",
            ),
            IndexModel(
                [
                    ("is_road_related", ASCENDING),
                    ("status", ASCENDING),
                    ("portal_updated_at", DESCENDING),
                ],
                name="idx_road_status_updated",
            ),
            IndexModel([("state", ASCENDING)], name="idx_state"),
            IndexModel([("city", ASCENDING)], name="idx_city"),
            IndexModel([("source", ASCENDING)], name="idx_source"),
            IndexModel([("subcategories", ASCENDING)], name="idx_subcategories"),
            IndexModel([("estimated_value_inr", ASCENDING)], name="idx_estimated_value"),
            IndexModel(
                [
                    ("title", TEXT),
                    ("organization", TEXT),
                    ("portal_tender_id", TEXT),
                    ("state", TEXT),
                ],
                name="idx_text_search",
                weights={"title": 10, "portal_tender_id": 8, "organization": 5, "state": 3},
            ),
        ]
    )

    raw_pages = db[RAW_PAGES_COLLECTION]
    await raw_pages.create_indexes(
        [
            IndexModel(
                [("source", ASCENDING), ("url", ASCENDING), ("fetched_at", DESCENDING)],
                name="idx_raw_source_url_time",
            ),
            IndexModel([("run_id", ASCENDING)], name="idx_raw_run_id"),
        ]
    )

    scrape_runs = db[SCRAPE_RUNS_COLLECTION]
    await scrape_runs.create_indexes(
        [
            IndexModel([("run_id", ASCENDING)], name="uq_run_id", unique=True),
            IndexModel(
                [("source", ASCENDING), ("started_at", DESCENDING)],
                name="idx_runs_source_started",
            ),
        ]
    )
    logger.info(
        "Verified MongoDB indexes on %s, %s, %s",
        TENDERS_COLLECTION,
        RAW_PAGES_COLLECTION,
        SCRAPE_RUNS_COLLECTION,
    )
