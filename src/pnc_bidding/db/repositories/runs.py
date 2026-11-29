"""Audit trail repository for scrape runs."""

from __future__ import annotations

from typing import Any

from pymongo import DESCENDING
from pymongo.asynchronous.database import AsyncDatabase

from pnc_bidding.db.indexes import SCRAPE_RUNS_COLLECTION
from pnc_bidding.domain.models import ScrapeRun, SourceId


class ScrapeRunRepository:
    """Stores per-source scrape run metadata and health status."""

    def __init__(self, db: AsyncDatabase[dict[str, Any]]) -> None:
        self._col = db[SCRAPE_RUNS_COLLECTION]

    async def create(self, run: ScrapeRun) -> None:
        await self._col.insert_one(run.model_dump(mode="python"))

    async def update(self, run: ScrapeRun) -> None:
        await self._col.replace_one(
            {"run_id": run.run_id}, run.model_dump(mode="python"), upsert=True
        )

    async def list_recent(
        self,
        *,
        source: SourceId | None = None,
        limit: int = 20,
    ) -> list[ScrapeRun]:
        flt: dict[str, Any] = {"source": source.value} if source else {}
        cursor = (
            self._col.find(flt, projection={"_id": 0}).sort("started_at", DESCENDING).limit(limit)
        )
        docs = await cursor.to_list(length=limit)
        return [ScrapeRun.model_validate(d) for d in docs]

    async def latest_by_source(self) -> dict[SourceId, ScrapeRun]:
        pipeline: list[dict[str, Any]] = [
            {"$sort": {"started_at": DESCENDING}},
            {"$group": {"_id": "$source", "latest": {"$first": "$$ROOT"}}},
        ]
        rows = await (await self._col.aggregate(pipeline)).to_list(length=20)
        result: dict[SourceId, ScrapeRun] = {}
        for row in rows:
            doc = dict(row["latest"])
            doc.pop("_id", None)
            run = ScrapeRun.model_validate(doc)
            result[run.source] = run
        return result
