"""Raw fetched HTML snapshot repository with deduplication by content hash."""

from __future__ import annotations

from typing import Any

from pymongo import DESCENDING
from pymongo.asynchronous.database import AsyncDatabase

from pnc_bidding.db.indexes import RAW_PAGES_COLLECTION
from pnc_bidding.domain.models import RawPage


class RawPageRepository:
    """Archives raw fetched HTML for offline re-parsing and LangChain reprocessing."""

    def __init__(self, db: AsyncDatabase[dict[str, Any]]) -> None:
        self._col = db[RAW_PAGES_COLLECTION]

    async def save_if_changed(self, page: RawPage) -> bool:
        """Persist snapshot only if its SHA-256 differs from the latest stored copy."""
        latest = await self._col.find_one(
            {"source": page.source.value, "url": page.url},
            projection={"content_sha256": 1},
            sort=[("fetched_at", DESCENDING)],
        )
        if latest and latest.get("content_sha256") == page.content_sha256:
            return False

        await self._col.insert_one(page.model_dump(mode="python"))
        return True
