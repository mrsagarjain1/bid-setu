"""Idempotent MongoDB index definitions for tenders, documents, chunks, briefs and run logs."""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any

from pymongo import ASCENDING, DESCENDING, TEXT, IndexModel
from pymongo.asynchronous.database import AsyncDatabase
from pymongo.errors import OperationFailure
from pymongo.operations import SearchIndexModel

logger = logging.getLogger(__name__)

TENDERS_COLLECTION = "tenders"
RAW_PAGES_COLLECTION = "raw_pages"
SCRAPE_RUNS_COLLECTION = "scrape_runs"
DOCUMENTS_COLLECTION = "tender_documents"
PAGES_COLLECTION = "tender_pages"
CHUNKS_COLLECTION = "tender_chunks"
BRIEFS_COLLECTION = "tender_briefs"
INGEST_RUNS_COLLECTION = "ingest_runs"

CHUNKS_VECTOR_INDEX = "tender_chunks_vector"
EMBEDDING_MODEL = "voyage-4"
"""Atlas Automated Embedding model: Atlas creates and stores the vectors for `embed_text`."""


def chunk_vector_index_definition() -> dict[str, Any]:
    """Atlas Vector Search index that embeds `embed_text` on its own and filters by tender."""
    return {
        "fields": [
            {
                "type": "autoEmbed",
                "modality": "text",
                "path": "embed_text",
                "model": EMBEDDING_MODEL,
            },
            {"type": "filter", "path": "tender_id"},
            {"type": "filter", "path": "doc_kind"},
        ]
    }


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

    await db[DOCUMENTS_COLLECTION].create_indexes(
        [
            IndexModel(
                [("tender_id", ASCENDING), ("order_index", ASCENDING)],
                name="idx_doc_tender_order",
            ),
            IndexModel([("status", ASCENDING)], name="idx_doc_status"),
        ]
    )
    await db[PAGES_COLLECTION].create_indexes(
        [
            IndexModel(
                [("doc_id", ASCENDING), ("page_no", ASCENDING)],
                name="uq_page_doc_no",
                unique=True,
            ),
            IndexModel([("tender_id", ASCENDING)], name="idx_page_tender"),
        ]
    )
    await db[CHUNKS_COLLECTION].create_indexes(
        [
            IndexModel(
                [("tender_id", ASCENDING), ("doc_id", ASCENDING), ("chunk_index", ASCENDING)],
                name="idx_chunk_tender_doc_index",
            ),
            IndexModel(
                [("doc_id", ASCENDING), ("batch_id", ASCENDING)], name="idx_chunk_doc_batch"
            ),
            IndexModel(
                [("text", TEXT), ("heading", TEXT)],
                name="idx_chunk_text",
                weights={"heading": 3, "text": 1},
                default_language="english",
            ),
        ]
    )
    await db[BRIEFS_COLLECTION].create_indexes(
        [IndexModel([("generated_at", DESCENDING)], name="idx_brief_generated")]
    )
    await db[INGEST_RUNS_COLLECTION].create_indexes(
        [
            IndexModel([("run_id", ASCENDING)], name="uq_ingest_run_id", unique=True),
            IndexModel([("started_at", DESCENDING)], name="idx_ingest_started"),
        ]
    )
    logger.info("Verified MongoDB indexes for the bid-setu collections")


async def ensure_search_indexes(db: AsyncDatabase[dict[str, Any]]) -> str:
    """Create the Atlas auto-embedding vector index on the chunks if it is missing.

    Returns 'exists', 'created' or 'unsupported' (a server without Atlas Search, such as a local
    MongoDB). The index takes a minute or two to become queryable; use `wait_until_queryable`.
    """
    collection = db[CHUNKS_COLLECTION]
    try:
        cursor = await collection.list_search_indexes(CHUNKS_VECTOR_INDEX)
        if await cursor.to_list(length=5):
            return "exists"
        await collection.create_search_index(
            SearchIndexModel(
                definition=chunk_vector_index_definition(),
                name=CHUNKS_VECTOR_INDEX,
                type="vectorSearch",
            )
        )
    except OperationFailure as exc:
        logger.warning("Vector search index is not available on this server: %s", exc)
        return "unsupported"
    logger.info("Created Atlas vector search index %s", CHUNKS_VECTOR_INDEX)
    return "created"


async def vector_index_queryable(db: AsyncDatabase[dict[str, Any]]) -> bool:
    """True when the vector index exists and Atlas reports it as ready to answer queries."""
    try:
        cursor = await db[CHUNKS_COLLECTION].list_search_indexes(CHUNKS_VECTOR_INDEX)
        found = await cursor.to_list(length=5)
    except OperationFailure:
        return False
    return bool(found and found[0].get("queryable"))


async def wait_until_queryable(
    db: AsyncDatabase[dict[str, Any]],
    *,
    timeout_seconds: float = 300.0,
    poll_seconds: float = 5.0,
) -> bool:
    """Wait for the vector index to become queryable. Returns False when the time runs out."""
    deadline = time.monotonic() + timeout_seconds
    while True:
        if await vector_index_queryable(db):
            return True
        if time.monotonic() >= deadline:
            return False
        await asyncio.sleep(poll_seconds)
