"""Repositories for tender document records and the text of their pages."""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from pymongo import ReplaceOne
from pymongo.asynchronous.database import AsyncDatabase

from bid_setu.db.indexes import DOCUMENTS_COLLECTION, PAGES_COLLECTION
from bid_setu.domain.documents import PageText, TenderDocumentRecord


def _record_to_doc(record: TenderDocumentRecord) -> dict[str, Any]:
    doc = record.model_dump(mode="python")
    doc["_id"] = doc.pop("id")
    return doc


def _doc_to_record(doc: dict[str, Any]) -> TenderDocumentRecord:
    data = dict(doc)
    data["id"] = str(data.pop("_id"))
    return TenderDocumentRecord.model_validate(data)


class DocumentRepository:
    """One record per file listed on a tender: what it is and how far reading it has got."""

    def __init__(self, db: AsyncDatabase[dict[str, Any]]) -> None:
        self._col = db[DOCUMENTS_COLLECTION]

    async def list_for_tender(self, tender_id: str) -> list[TenderDocumentRecord]:
        cursor = self._col.find({"tender_id": tender_id}).sort("order_index", 1)
        return [_doc_to_record(d) for d in await cursor.to_list(length=500)]

    async def get(self, doc_id: str) -> TenderDocumentRecord | None:
        doc = await self._col.find_one({"_id": doc_id})
        return _doc_to_record(doc) if doc is not None else None

    async def save(self, record: TenderDocumentRecord) -> None:
        """Insert the record or replace the stored one."""
        await self._col.replace_one({"_id": record.id}, _record_to_doc(record), upsert=True)

    async def delete_many(self, doc_ids: Iterable[str]) -> int:
        ids = list(doc_ids)
        if not ids:
            return 0
        result = await self._col.delete_many({"_id": {"$in": ids}})
        return int(result.deleted_count)

    async def delete_for_tender(self, tender_id: str) -> int:
        result = await self._col.delete_many({"tender_id": tender_id})
        return int(result.deleted_count)


class PageRepository:
    """Cleaned text of every page of every document, kept to check quotes against."""

    def __init__(self, db: AsyncDatabase[dict[str, Any]]) -> None:
        self._col = db[PAGES_COLLECTION]

    async def replace_for_document(
        self,
        doc_id: str,
        tender_id: str,
        pages: list[PageText],
    ) -> None:
        """Store the pages of one document, then remove stored pages beyond the new last page."""
        if pages:
            await self._col.bulk_write(
                [
                    ReplaceOne(
                        {"_id": f"{doc_id}:{page.page_no}"},
                        {
                            "_id": f"{doc_id}:{page.page_no}",
                            "doc_id": doc_id,
                            "tender_id": tender_id,
                            "page_no": page.page_no,
                            "text": page.text,
                            "ocr": page.ocr,
                        },
                        upsert=True,
                    )
                    for page in pages
                ],
                ordered=False,
            )
        last = max((page.page_no for page in pages), default=0)
        await self._col.delete_many({"doc_id": doc_id, "page_no": {"$gt": last}})

    async def get_document_pages(self, doc_id: str) -> dict[int, PageText]:
        cursor = self._col.find({"doc_id": doc_id}).sort("page_no", 1)
        docs = await cursor.to_list(length=5000)
        return {
            int(d["page_no"]): PageText(
                doc_id=doc_id,
                tender_id=str(d["tender_id"]),
                page_no=int(d["page_no"]),
                text=str(d.get("text", "")),
                ocr=bool(d.get("ocr", False)),
            )
            for d in docs
        }

    async def get_pages(self, doc_id: str, page_numbers: Iterable[int]) -> dict[int, PageText]:
        """Only the listed pages of a document (used to check quotes against a passage)."""
        wanted = sorted({n for n in page_numbers if n >= 1})
        if not wanted:
            return {}
        cursor = self._col.find({"doc_id": doc_id, "page_no": {"$in": wanted}})
        docs = await cursor.to_list(length=len(wanted))
        return {
            int(d["page_no"]): PageText(
                doc_id=doc_id,
                tender_id=str(d["tender_id"]),
                page_no=int(d["page_no"]),
                text=str(d.get("text", "")),
                ocr=bool(d.get("ocr", False)),
            )
            for d in docs
        }

    async def delete_for_documents(self, doc_ids: Iterable[str]) -> int:
        ids = list(doc_ids)
        if not ids:
            return 0
        result = await self._col.delete_many({"doc_id": {"$in": ids}})
        return int(result.deleted_count)
