"""Repository for tender chunks: storage and the two search legs (MongoDB text and Atlas vector)."""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from pymongo.asynchronous.database import AsyncDatabase

from bid_setu.db.indexes import CHUNKS_COLLECTION, CHUNKS_VECTOR_INDEX
from bid_setu.domain.documents import ChunkHit, TenderChunk

_HIT_FIELDS = (
    "tender_id",
    "doc_id",
    "doc_kind",
    "doc_label",
    "corrigendum_no",
    "doc_order",
    "chunk_index",
    "page_start",
    "page_end",
    "heading",
    "text",
    "from_ocr",
)


def _chunk_to_doc(chunk: TenderChunk) -> dict[str, Any]:
    doc = chunk.model_dump(mode="python")
    doc["_id"] = doc.pop("id")
    return doc


def _doc_to_hit(doc: dict[str, Any]) -> ChunkHit:
    data = {name: doc.get(name) for name in _HIT_FIELDS}
    data["id"] = str(doc["_id"])
    data["score"] = float(doc.get("score", 0.0))
    data["from_ocr"] = bool(data["from_ocr"])
    data["doc_order"] = int(data["doc_order"] or 0)
    return ChunkHit.model_validate(data)


class ChunkRepository:
    """Passages of tender documents. Atlas builds the embeddings of `embed_text` on its own."""

    def __init__(self, db: AsyncDatabase[dict[str, Any]]) -> None:
        self._col = db[CHUNKS_COLLECTION]

    async def replace_for_document(self, doc_id: str, chunks: list[TenderChunk]) -> None:
        """Insert the new chunks first, then delete the document's older ones.

        Searches running meanwhile may see both generations for a moment, but never none.
        """
        if chunks:
            await self._col.insert_many([_chunk_to_doc(c) for c in chunks], ordered=False)
        stale: dict[str, Any] = {"doc_id": doc_id}
        if chunks:
            stale["batch_id"] = {"$ne": chunks[0].batch_id}
        await self._col.delete_many(stale)

    async def delete_for_documents(self, doc_ids: Iterable[str]) -> int:
        ids = list(doc_ids)
        if not ids:
            return 0
        result = await self._col.delete_many({"doc_id": {"$in": ids}})
        return int(result.deleted_count)

    async def count_for_tender(self, tender_id: str) -> int:
        return int(await self._col.count_documents({"tender_id": tender_id}))

    async def text_search(
        self,
        query: str,
        tender_ids: list[str] | None,
        limit: int,
    ) -> list[ChunkHit]:
        """Keyword search with the MongoDB text index (stemmed, ranked by text score)."""
        match: dict[str, Any] = {"$text": {"$search": query}}
        if tender_ids:
            match["tender_id"] = {"$in": tender_ids}
        pipeline: list[dict[str, Any]] = [
            {"$match": match},  # a $text match must be the first stage
            {"$addFields": {"score": {"$meta": "textScore"}}},
            {"$sort": {"score": -1}},
            {"$limit": limit},
            {"$project": {"embed_text": 0}},
        ]
        cursor = await self._col.aggregate(pipeline)
        return [_doc_to_hit(d) for d in await cursor.to_list(length=limit)]

    async def vector_search(
        self,
        query: str,
        tender_ids: list[str] | None,
        limit: int,
        num_candidates: int,
    ) -> list[ChunkHit]:
        """Meaning-based search: Atlas turns the query into a vector with the same model."""
        stage: dict[str, Any] = {
            "index": CHUNKS_VECTOR_INDEX,
            "path": "embed_text",
            "query": query,
            "numCandidates": max(num_candidates, limit),
            "limit": limit,
        }
        if tender_ids:
            stage["filter"] = {"tender_id": {"$in": tender_ids}}
        pipeline: list[dict[str, Any]] = [
            {"$vectorSearch": stage},
            {"$addFields": {"score": {"$meta": "vectorSearchScore"}}},
            {"$project": {"embed_text": 0}},
        ]
        cursor = await self._col.aggregate(pipeline)
        return [_doc_to_hit(d) for d in await cursor.to_list(length=limit)]

    async def first_chunks(self, doc_ids: list[str], per_document: int = 1) -> list[ChunkHit]:
        """The opening chunks of the given documents, in document and reading order."""
        if not doc_ids:
            return []
        cursor = (
            self._col.find(
                {"doc_id": {"$in": doc_ids}, "chunk_index": {"$lt": per_document}},
                {"embed_text": 0},
            )
            .sort([("doc_order", 1), ("chunk_index", 1)])
            .limit(len(doc_ids) * per_document)
        )
        return [_doc_to_hit(d) for d in await cursor.to_list(length=len(doc_ids) * per_document)]

    async def get_many(self, chunk_ids: list[str]) -> list[ChunkHit]:
        if not chunk_ids:
            return []
        cursor = self._col.find({"_id": {"$in": chunk_ids}}, {"embed_text": 0})
        return [_doc_to_hit(d) for d in await cursor.to_list(length=len(chunk_ids))]
