"""Tender repository: upserts with change history, filtering, facets, and stats."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Literal

from pymongo import ASCENDING, DESCENDING
from pymongo.asynchronous.database import AsyncDatabase

from bid_setu.db.indexes import TENDERS_COLLECTION
from bid_setu.domain.classifier import SUBCATEGORY_CATALOG, get_subcategory_label
from bid_setu.domain.models import (
    IST,
    SourceId,
    Tender,
    TenderChangeEvent,
    TenderStatus,
    compute_tender_status,
)

SortOrder = Literal["latest_updated", "closing_soon", "closing_latest", "value_desc", "value_asc"]
UpsertOutcome = Literal["inserted", "updated", "unchanged"]


@dataclass(frozen=True)
class TenderQuery:
    """Validated query criteria for tender listing and filtering."""

    status: Literal["active", "expired", "all"] = "active"
    road_only: bool = True
    q: str | None = None
    state: str | None = None
    city: str | None = None
    source: SourceId | None = None
    subcategory: str | None = None
    organization: str | None = None
    has_corrigendum: bool | None = None
    value_min: float | None = None
    value_max: float | None = None
    closing_from: datetime | None = None
    closing_to: datetime | None = None
    sort: SortOrder = "latest_updated"
    page: int = 1
    page_size: int = 50


def _tender_to_doc(tender: Tender) -> dict[str, Any]:
    doc = tender.model_dump(mode="python")
    doc["_id"] = doc.pop("id")
    return doc


def _doc_to_tender(doc: dict[str, Any]) -> Tender:
    data = dict(doc)
    data["id"] = str(data.pop("_id"))
    return Tender.model_validate(data)


def _status_filter(status: Literal["active", "expired", "all"], now: datetime) -> dict[str, Any]:
    if status == "active":
        return {"status": TenderStatus.ACTIVE.value, "closing_at": {"$gt": now}}
    if status == "expired":
        return {
            "$or": [
                {"status": TenderStatus.EXPIRED.value},
                {"closing_at": {"$lte": now}},
            ]
        }
    return {}


_READ_PROJECTION = {"ai.search_text": 0}
"""Reads for listings and details leave out the brief text used only by the keyword search."""

_AMOUNT_FIELDS: tuple[tuple[str, str], ...] = (
    ("estimated_value_inr", "estimated_value_raw"),
    ("emd_inr", "emd_raw"),
    ("document_fee_inr", "document_fee_raw"),
)
_TEXT_BOUND_AI_FIELDS = ("embedding", "embedding_model", "processed_at")


def merge_preserved_fields(existing: dict[str, Any], new_doc: dict[str, Any]) -> dict[str, Any]:
    """Keep what bid-setu added to a stored tender when a scrape rebuilds it from the portal.

    The portal does not give the brief or the NIT amounts, so a scrape update must not wipe them:
    - the brief fields in `ai` stay (they belong to the documents, not to the scraped text), while
      the older embedding fields are cleared when the scraped text changed;
    - an amount the scrape leaves empty keeps its stored value.
    """
    merged = dict(new_doc)

    old_ai = existing.get("ai") or {}
    if old_ai:
        kept = dict(old_ai)
        if existing.get("text_for_ai") != merged.get("text_for_ai"):
            for name in _TEXT_BOUND_AI_FIELDS:
                kept[name] = None
        merged["ai"] = {**(merged.get("ai") or {}), **kept}

    carried = False
    for value_key, raw_key in _AMOUNT_FIELDS:
        if merged.get(value_key) is None and existing.get(value_key) is not None:
            merged[value_key] = existing[value_key]
            merged[raw_key] = existing.get(raw_key)
            carried = True
    if carried:
        merged["amounts_source"] = existing.get("amounts_source")
    return merged


def plan_amount_update(
    existing: dict[str, Any],
    amounts: dict[str, int | None],
) -> dict[str, Any]:
    """Fields to set when amounts read from the documents are written back to the tender.

    A value the portal gave stays; only empty fields and values that an earlier brief wrote can be
    filled or replaced.
    """
    from_brief = existing.get("amounts_source") == "brief"
    updates: dict[str, Any] = {}
    for field_name, value in amounts.items():
        if value is None:
            continue
        current = existing.get(field_name)
        if (current is None or from_brief) and current != float(value):
            updates[field_name] = float(value)
    if updates:
        updates["amounts_source"] = "brief"
    return updates


class TenderRepository:
    """MongoDB persistence and query interface for tenders."""

    def __init__(self, db: AsyncDatabase[dict[str, Any]]) -> None:
        self._col = db[TENDERS_COLLECTION]

    async def upsert(self, tender: Tender) -> UpsertOutcome:
        """Insert or update a tender while preserving history and AI metadata."""
        existing = await self._col.find_one({"_id": tender.id})
        if existing is None:
            await self._col.insert_one(_tender_to_doc(tender))
            return "inserted"

        now = tender.last_seen_at
        existing_hash = existing.get("content_hash")
        computed_status = compute_tender_status(tender.closing_at, now=now)

        if existing_hash == tender.content_hash:
            update_fields: dict[str, Any] = {"last_seen_at": now}
            if existing.get("status") != computed_status.value:
                update_fields["status"] = computed_status.value
            await self._col.update_one({"_id": tender.id}, {"$set": update_fields})
            return "unchanged"

        new_doc = merge_preserved_fields(existing, _tender_to_doc(tender))

        # Record concrete field-level changes (corrigendum date extensions, new docs, etc.)
        changes: list[dict[str, Any]] = list(existing.get("change_history", []))
        tracked_pairs = [
            ("title", existing.get("title"), tender.title),
            (
                "closing_at",
                _iso_or_none(existing.get("closing_at")),
                _iso_or_none(tender.closing_at),
            ),
            ("state", existing.get("state"), tender.state),
            (
                "estimated_value_inr",
                existing.get("estimated_value_inr"),
                new_doc.get("estimated_value_inr"),
            ),
            ("documents_count", len(existing.get("documents", [])), len(tender.documents)),
        ]
        for field_name, old_val, new_val in tracked_pairs:
            if str(old_val) != str(new_val):
                changes.append(
                    TenderChangeEvent(
                        recorded_at=now,
                        field=field_name,
                        old_value=None if old_val is None else str(old_val),
                        new_value=None if new_val is None else str(new_val),
                    ).model_dump(mode="python")
                )

        new_doc["first_seen_at"] = existing.get("first_seen_at", tender.first_seen_at)
        new_doc["portal_updated_at"] = now
        new_doc["change_history"] = changes[-50:]  # cap per-document history growth

        await self._col.replace_one({"_id": tender.id}, new_doc)
        return "updated"

    async def mark_expired(self, *, now: datetime | None = None) -> int:
        """Flip stored active tenders whose closing time has passed to expired."""
        ref = now or datetime.now(UTC)
        res = await self._col.update_many(
            {"status": TenderStatus.ACTIVE.value, "closing_at": {"$lte": ref}},
            {"$set": {"status": TenderStatus.EXPIRED.value}},
        )
        return int(res.modified_count)

    async def get_by_id(self, tender_id: str) -> Tender | None:
        doc = await self._col.find_one({"_id": tender_id}, projection=_READ_PROJECTION)
        if doc is None and not tender_id.startswith("tnd_"):
            doc = await self._col.find_one(
                {"portal_tender_id": tender_id}, projection=_READ_PROJECTION
            )
        return _doc_to_tender(doc) if doc is not None else None

    async def apply_brief(
        self,
        tender_id: str,
        *,
        ai_fields: dict[str, Any],
        amounts: dict[str, int | None],
    ) -> dict[str, Any]:
        """Store the brief fields on the tender and fill in amounts read from its documents.

        Returns the amount fields that were written (empty when the portal's values stay).
        """
        existing = await self._col.find_one({"_id": tender_id})
        if existing is None:
            return {}
        amount_updates = plan_amount_update(existing, amounts)
        if isinstance(existing.get("ai"), dict):
            updates: dict[str, Any] = {f"ai.{name}": value for name, value in ai_fields.items()}
        else:
            updates = {"ai": dict(ai_fields)}
        updates.update(amount_updates)
        await self._col.update_one({"_id": tender_id}, {"$set": updates})
        return amount_updates

    async def list_ids_for_ingest(
        self,
        *,
        status: Literal["active", "all"] = "active",
        road_only: bool = True,
        limit: int | None = None,
        now: datetime | None = None,
    ) -> list[str]:
        """Ids of the tenders whose documents should be read, those closing soonest first."""
        ref = now or datetime.now(UTC)
        clauses: list[dict[str, Any]] = []
        status_clause = _status_filter(status, ref)
        if status_clause:
            clauses.append(status_clause)
        if road_only:
            clauses.append({"is_road_related": True})
        flt: dict[str, Any] = {"$and": clauses} if clauses else {}
        cursor = self._col.find(flt, {"_id": 1}).sort(
            [("closing_at", ASCENDING), ("portal_updated_at", DESCENDING)]
        )
        if limit is not None:
            cursor = cursor.limit(limit)
        docs = await cursor.to_list(length=limit or 5000)
        return [str(d["_id"]) for d in docs]

    async def search(
        self,
        query: TenderQuery,
        *,
        now: datetime | None = None,
    ) -> tuple[list[Tender], int]:
        ref = now or datetime.now(UTC)
        mongo_filter = self._build_filter(query, ref)
        sort_spec = self._build_sort(query.sort)

        total = await self._col.count_documents(mongo_filter)
        if total == 0:
            return [], 0

        skip = (query.page - 1) * query.page_size
        cursor = (
            self._col.find(mongo_filter, projection=_READ_PROJECTION)
            .sort(sort_spec)
            .skip(skip)
            .limit(query.page_size)
        )
        docs = await cursor.to_list(length=query.page_size)
        return [_doc_to_tender(d) for d in docs], total

    async def get_filter_facets(
        self,
        *,
        road_only: bool = True,
        status: Literal["active", "expired", "all"] = "active",
        now: datetime | None = None,
    ) -> dict[str, Any]:
        ref = now or datetime.now(UTC)
        base_match: dict[str, Any] = _status_filter(status, ref)
        if road_only:
            base_match["is_road_related"] = True

        pipeline: list[dict[str, Any]] = [
            {"$match": base_match},
            {
                "$facet": {
                    "states": [
                        {"$match": {"state": {"$nin": [None, ""]}}},
                        {"$group": {"_id": "$state", "count": {"$sum": 1}}},
                        {"$sort": {"count": -1, "_id": 1}},
                    ],
                    "cities": [
                        {"$match": {"city": {"$nin": [None, ""]}}},
                        {"$group": {"_id": "$city", "count": {"$sum": 1}}},
                        {"$sort": {"count": -1, "_id": 1}},
                    ],
                    "sources": [
                        {"$group": {"_id": "$source", "count": {"$sum": 1}}},
                        {"$sort": {"count": -1, "_id": 1}},
                    ],
                    "organizations": [
                        {"$match": {"organization": {"$nin": [None, ""]}}},
                        {"$group": {"_id": "$organization", "count": {"$sum": 1}}},
                        {"$sort": {"count": -1, "_id": 1}},
                        {"$limit": 50},
                    ],
                    "bounds": [
                        {
                            "$group": {
                                "_id": None,
                                "value_min_inr": {"$min": "$estimated_value_inr"},
                                "value_max_inr": {"$max": "$estimated_value_inr"},
                                "closing_min": {"$min": "$closing_at"},
                                "closing_max": {"$max": "$closing_at"},
                            }
                        }
                    ],
                }
            },
        ]
        result = await (await self._col.aggregate(pipeline)).to_list(length=1)
        facet = result[0] if result else {}
        bounds = (facet.get("bounds") or [{}])[0]
        return {
            "states": [{"value": x["_id"], "count": x["count"]} for x in facet.get("states", [])],
            "cities": [{"value": x["_id"], "count": x["count"]} for x in facet.get("cities", [])],
            "sources": [{"value": x["_id"], "count": x["count"]} for x in facet.get("sources", [])],
            "organizations": [
                {"value": x["_id"], "count": x["count"]} for x in facet.get("organizations", [])
            ],
            "value_min_inr": bounds.get("value_min_inr"),
            "value_max_inr": bounds.get("value_max_inr"),
            "closing_min": bounds.get("closing_min"),
            "closing_max": bounds.get("closing_max"),
        }

    async def get_category_counts(
        self,
        *,
        status: Literal["active", "expired", "all"] = "active",
        now: datetime | None = None,
    ) -> list[dict[str, Any]]:
        ref = now or datetime.now(UTC)
        match_stage: dict[str, Any] = {"is_road_related": True, **_status_filter(status, ref)}
        pipeline: list[dict[str, Any]] = [
            {"$match": match_stage},
            {"$unwind": "$subcategories"},
            {"$group": {"_id": "$subcategories", "count": {"$sum": 1}}},
            {"$sort": {"count": -1, "_id": 1}},
        ]
        rows = await (await self._col.aggregate(pipeline)).to_list(length=50)
        counts_map = {r["_id"]: int(r["count"]) for r in rows}

        # Include all catalog subcategories in stable order (non-zero first, then zero-count chips)
        items = [
            {
                "slug": slug,
                "label": get_subcategory_label(slug),
                "count": counts_map.get(slug, 0),
            }
            for slug in SUBCATEGORY_CATALOG
        ]
        items.sort(key=lambda x: (-x["count"], x["label"]))
        return items

    async def get_stats(
        self,
        *,
        road_only: bool = True,
        now: datetime | None = None,
    ) -> dict[str, Any]:
        ref = now or datetime.now(UTC)
        now_ist = ref.astimezone(IST)
        start_of_today_utc = now_ist.replace(hour=0, minute=0, second=0, microsecond=0).astimezone(
            UTC
        )
        end_of_today_utc = start_of_today_utc + timedelta(days=1)
        in_7_days_utc = ref + timedelta(days=7)

        base_match: dict[str, Any] = {"is_road_related": True} if road_only else {}
        pipeline: list[dict[str, Any]] = [
            {"$match": base_match},
            {
                "$facet": {
                    "total_all": [{"$count": "n"}],
                    "active": [
                        {
                            "$match": {
                                "status": TenderStatus.ACTIVE.value,
                                "closing_at": {"$gt": ref},
                            }
                        },
                        {"$count": "n"},
                    ],
                    "expired": [
                        {
                            "$match": {
                                "$or": [
                                    {"status": TenderStatus.EXPIRED.value},
                                    {"closing_at": {"$lte": ref}},
                                ]
                            }
                        },
                        {"$count": "n"},
                    ],
                    "closing_today": [
                        {
                            "$match": {
                                "status": TenderStatus.ACTIVE.value,
                                "closing_at": {"$gt": ref, "$lt": end_of_today_utc},
                            }
                        },
                        {"$count": "n"},
                    ],
                    "closing_within_7_days": [
                        {
                            "$match": {
                                "status": TenderStatus.ACTIVE.value,
                                "closing_at": {"$gt": ref, "$lte": in_7_days_utc},
                            }
                        },
                        {"$count": "n"},
                    ],
                    "updated_today": [
                        {"$match": {"portal_updated_at": {"$gte": start_of_today_utc}}},
                        {"$count": "n"},
                    ],
                    "with_corrigendum": [
                        {
                            "$match": {
                                "status": TenderStatus.ACTIVE.value,
                                "closing_at": {"$gt": ref},
                                "has_corrigendum": True,
                            }
                        },
                        {"$count": "n"},
                    ],
                    "active_by_source": [
                        {
                            "$match": {
                                "status": TenderStatus.ACTIVE.value,
                                "closing_at": {"$gt": ref},
                            }
                        },
                        {"$group": {"_id": "$source", "count": {"$sum": 1}}},
                    ],
                }
            },
        ]
        result = await (await self._col.aggregate(pipeline)).to_list(length=1)
        f = result[0] if result else {}

        def _count(key: str) -> int:
            rows = f.get(key) or []
            return int(rows[0]["n"]) if rows else 0

        return {
            "total_tenders": _count("total_all"),
            "active_tenders": _count("active"),
            "expired_tenders": _count("expired"),
            "closing_today": _count("closing_today"),
            "closing_within_7_days": _count("closing_within_7_days"),
            "updated_today": _count("updated_today"),
            "active_with_corrigendum": _count("with_corrigendum"),
            "active_by_source": {
                r["_id"]: int(r["count"]) for r in (f.get("active_by_source") or [])
            },
        }

    @staticmethod
    def _build_filter(query: TenderQuery, now: datetime) -> dict[str, Any]:
        clauses: list[dict[str, Any]] = []

        status_clause = _status_filter(query.status, now)
        if status_clause:
            clauses.append(status_clause)

        if query.road_only:
            clauses.append({"is_road_related": True})

        if query.source is not None:
            clauses.append({"source": query.source.value})

        if query.state:
            clauses.append(
                {"state": {"$regex": f"^{re.escape(query.state.strip())}$", "$options": "i"}}
            )

        if query.city:
            clauses.append(
                {"city": {"$regex": f"^{re.escape(query.city.strip())}$", "$options": "i"}}
            )

        if query.subcategory:
            clauses.append({"subcategories": query.subcategory.strip().lower()})

        if query.organization:
            clauses.append(
                {"organization": {"$regex": re.escape(query.organization.strip()), "$options": "i"}}
            )

        if query.has_corrigendum is not None:
            clauses.append({"has_corrigendum": query.has_corrigendum})

        if query.value_min is not None or query.value_max is not None:
            val_range: dict[str, Any] = {}
            if query.value_min is not None:
                val_range["$gte"] = query.value_min
            if query.value_max is not None:
                val_range["$lte"] = query.value_max
            clauses.append({"estimated_value_inr": val_range})

        if query.closing_from is not None or query.closing_to is not None:
            date_range: dict[str, Any] = {}
            if query.closing_from is not None:
                date_range["$gte"] = query.closing_from
            if query.closing_to is not None:
                date_range["$lte"] = query.closing_to
            clauses.append({"closing_at": date_range})

        if query.q and query.q.strip():
            escaped = re.escape(query.q.strip())
            rx = {"$regex": escaped, "$options": "i"}
            clauses.append(
                {
                    "$or": [
                        {"title": rx},
                        {"portal_tender_id": rx},
                        {"organization": rx},
                        {"state": rx},
                        {"city": rx},
                        {"keywords_matched": rx},
                        {"ai.search_text": rx},
                    ]
                }
            )

        if not clauses:
            return {}
        if len(clauses) == 1:
            return clauses[0]
        return {"$and": clauses}

    @staticmethod
    def _build_sort(sort: SortOrder) -> list[tuple[str, int]]:
        if sort == "closing_soon":
            return [("closing_at", ASCENDING), ("portal_updated_at", DESCENDING)]
        if sort == "closing_latest":
            return [("closing_at", DESCENDING), ("portal_updated_at", DESCENDING)]
        if sort == "value_desc":
            return [("estimated_value_inr", DESCENDING), ("portal_updated_at", DESCENDING)]
        if sort == "value_asc":
            return [("estimated_value_inr", ASCENDING), ("portal_updated_at", DESCENDING)]
        return [("portal_updated_at", DESCENDING), ("closing_at", ASCENDING)]


def _iso_or_none(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.isoformat()
    return str(value)
