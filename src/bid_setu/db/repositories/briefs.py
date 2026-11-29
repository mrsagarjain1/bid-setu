"""Repository for stored tender briefs (one per tender) and ingest run records."""

from __future__ import annotations

from typing import Any

from pymongo import DESCENDING
from pymongo.asynchronous.database import AsyncDatabase

from bid_setu.db.indexes import BRIEFS_COLLECTION, INGEST_RUNS_COLLECTION
from bid_setu.domain.brief import TenderBrief
from bid_setu.domain.documents import IngestRun


class BriefRepository:
    """Stores the brief of each tender. The JSON form is stored because BSON has no plain date."""

    def __init__(self, db: AsyncDatabase[dict[str, Any]]) -> None:
        self._col = db[BRIEFS_COLLECTION]

    async def get(self, tender_id: str) -> TenderBrief | None:
        doc = await self._col.find_one({"_id": tender_id})
        if doc is None:
            return None
        data = dict(doc)
        data.pop("_id", None)
        return TenderBrief.model_validate(data)

    async def save(self, brief: TenderBrief) -> None:
        doc = brief.model_dump(mode="json")
        doc["_id"] = brief.tender_id
        doc["generated_at"] = brief.generated_at  # a real datetime, for the index
        await self._col.replace_one({"_id": brief.tender_id}, doc, upsert=True)

    async def delete(self, tender_id: str) -> bool:
        result = await self._col.delete_one({"_id": tender_id})
        return result.deleted_count > 0

    async def signatures(self, tender_ids: list[str]) -> dict[str, str]:
        """Input signature of the stored brief of each given tender (the ones that have one)."""
        if not tender_ids:
            return {}
        cursor = self._col.find({"_id": {"$in": tender_ids}}, {"input_signature": 1})
        docs = await cursor.to_list(length=len(tender_ids))
        return {str(d["_id"]): str(d.get("input_signature", "")) for d in docs}


class IngestRunRepository:
    """Audit trail of ingest runs."""

    def __init__(self, db: AsyncDatabase[dict[str, Any]]) -> None:
        self._col = db[INGEST_RUNS_COLLECTION]

    async def create(self, run: IngestRun) -> None:
        await self._col.insert_one(run.model_dump(mode="python"))

    async def update(self, run: IngestRun) -> None:
        await self._col.replace_one(
            {"run_id": run.run_id}, run.model_dump(mode="python"), upsert=True
        )

    async def get(self, run_id: str) -> IngestRun | None:
        doc = await self._col.find_one({"run_id": run_id}, projection={"_id": 0})
        return IngestRun.model_validate(doc) if doc is not None else None

    async def list_recent(self, *, limit: int = 20) -> list[IngestRun]:
        cursor = self._col.find({}, projection={"_id": 0}).sort("started_at", DESCENDING)
        docs = await cursor.limit(limit).to_list(length=limit)
        return [IngestRun.model_validate(d) for d in docs]
