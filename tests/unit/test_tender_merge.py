"""A scrape update must not wipe the brief or the amounts read from the documents."""

from __future__ import annotations

import copy
from datetime import timedelta
from typing import Any

from bid_setu.db.repositories.tenders import (
    TenderRepository,
    _doc_to_tender,
    merge_preserved_fields,
    plan_amount_update,
)
from bid_setu.domain.models import DocumentKind, TenderAiFields
from fakes import NOW, make_tender


def _stored(**overrides: Any) -> dict[str, Any]:
    doc = {
        "text_for_ai": "old text",
        "estimated_value_inr": 35_675_100_000.0,
        "estimated_value_raw": None,
        "emd_inr": 356_751_000.0,
        "emd_raw": None,
        "document_fee_inr": None,
        "document_fee_raw": None,
        "amounts_source": "brief",
        "ai": {
            "summary": "five lines",
            "search_text": "tunnel",
            "brief_generated_at": NOW,
            "brief_signature": "sig",
            "embedding": [0.1],
            "embedding_model": "m",
            "processed_at": NOW,
        },
    }
    doc.update(overrides)
    return doc


def _scraped(**overrides: Any) -> dict[str, Any]:
    doc = {
        "text_for_ai": "old text",
        "estimated_value_inr": None,
        "estimated_value_raw": None,
        "emd_inr": None,
        "emd_raw": None,
        "document_fee_inr": None,
        "document_fee_raw": None,
        "amounts_source": None,
        "ai": TenderAiFields().model_dump(),
    }
    doc.update(overrides)
    return doc


# ----------------------------------------------------------------------------- merge helper


def test_the_brief_and_amounts_survive_a_scrape_that_leaves_them_empty():
    merged = merge_preserved_fields(_stored(), _scraped())
    assert merged["ai"]["summary"] == "five lines"
    assert merged["ai"]["brief_signature"] == "sig"
    assert merged["estimated_value_inr"] == 35_675_100_000.0
    assert merged["emd_inr"] == 356_751_000.0
    assert merged["document_fee_inr"] is None
    assert merged["amounts_source"] == "brief"


def test_older_embedding_fields_are_cleared_only_when_the_scraped_text_changed():
    same = merge_preserved_fields(_stored(), _scraped(text_for_ai="old text"))
    assert same["ai"]["embedding"] == [0.1]
    changed = merge_preserved_fields(_stored(), _scraped(text_for_ai="new text with a new date"))
    assert changed["ai"]["embedding"] is None and changed["ai"]["embedding_model"] is None
    assert changed["ai"]["summary"] == "five lines"  # the brief belongs to the documents


def test_an_amount_the_portal_gives_wins_over_the_stored_one():
    merged = merge_preserved_fields(_stored(), _scraped(estimated_value_inr=100.0))
    assert merged["estimated_value_inr"] == 100.0
    assert merged["emd_inr"] == 356_751_000.0


def test_nothing_is_added_to_a_tender_that_never_had_a_brief():
    existing = _stored(
        estimated_value_inr=None,
        emd_inr=None,
        amounts_source=None,
        ai=TenderAiFields().model_dump(),
    )
    merged = merge_preserved_fields(existing, _scraped())
    assert merged["amounts_source"] is None
    assert merged["ai"]["summary"] is None


# ----------------------------------------------------------------------------- amount planning


def test_amounts_fill_empty_fields_and_never_replace_a_portal_value():
    existing = {"estimated_value_inr": 500.0, "emd_inr": None, "document_fee_inr": None}
    updates = plan_amount_update(
        existing,
        {"estimated_value_inr": 999, "emd_inr": 50, "document_fee_inr": None},
    )
    assert updates == {"emd_inr": 50.0, "amounts_source": "brief"}


def test_a_later_brief_may_replace_values_an_earlier_brief_wrote():
    existing = {"estimated_value_inr": 500.0, "emd_inr": 5.0, "amounts_source": "brief"}
    updates = plan_amount_update(existing, {"estimated_value_inr": 999, "emd_inr": 5})
    assert updates == {"estimated_value_inr": 999.0, "amounts_source": "brief"}


def test_no_update_when_nothing_changes():
    existing = {"estimated_value_inr": 999.0, "amounts_source": "brief"}
    assert plan_amount_update(existing, {"estimated_value_inr": 999, "emd_inr": None}) == {}


# ----------------------------------------------------------------------------- full round trip


class FakeCollection:
    """Just enough of a MongoDB collection for the upsert and brief write-back paths."""

    def __init__(self) -> None:
        self.docs: dict[str, dict[str, Any]] = {}

    async def find_one(self, flt: dict[str, Any], **_: Any) -> dict[str, Any] | None:
        doc = self.docs.get(flt["_id"])
        return copy.deepcopy(doc) if doc is not None else None

    async def insert_one(self, doc: dict[str, Any]) -> None:
        self.docs[doc["_id"]] = copy.deepcopy(doc)

    async def replace_one(self, flt: dict[str, Any], doc: dict[str, Any]) -> None:
        self.docs[flt["_id"]] = copy.deepcopy(doc)

    async def update_one(self, flt: dict[str, Any], update: dict[str, Any]) -> None:
        doc = self.docs[flt["_id"]]
        for path, value in update["$set"].items():
            target = doc
            *parents, last = path.split(".")
            for part in parents:
                target = target.setdefault(part, {})
            target[last] = value


def _repo() -> tuple[TenderRepository, FakeCollection]:
    repo = TenderRepository.__new__(TenderRepository)
    collection = FakeCollection()
    repo._col = collection  # type: ignore[assignment]
    return repo, collection


async def test_scrape_after_a_brief_keeps_everything_and_records_only_real_changes():
    repo, collection = _repo()
    tender = make_tender(documents=[(DocumentKind.NIT, "NIT", "https://x/nit.pdf")])
    assert await repo.upsert(tender) == "inserted"

    written = await repo.apply_brief(
        tender.id,
        ai_fields={"summary": "five lines", "search_text": "tunnel", "brief_signature": "sig"},
        amounts={
            "estimated_value_inr": 35_675_100_000,
            "emd_inr": 356_751_000,
            "document_fee_inr": None,
        },
    )
    assert written["amounts_source"] == "brief"
    stored = _doc_to_tender(collection.docs[tender.id])
    assert stored.ai.summary == "five lines" and stored.estimated_value_inr == 35_675_100_000.0

    # the portal publishes a corrigendum: new document, new closing date, new content hash
    later = make_tender(
        documents=[
            (DocumentKind.NIT, "NIT", "https://x/nit.pdf"),
            (DocumentKind.CORRIGENDUM, "Corrigendum No. 1", "https://x/c1.pdf"),
        ],
        closing_at=NOW + timedelta(days=30),
        has_corrigendum=True,
    ).model_copy(update={"last_seen_at": NOW + timedelta(hours=6)})
    assert await repo.upsert(later) == "updated"

    after = _doc_to_tender(collection.docs[tender.id])
    assert after.ai.summary == "five lines" and after.ai.brief_signature == "sig"
    assert after.estimated_value_inr == 35_675_100_000.0 and after.emd_inr == 356_751_000.0
    assert after.amounts_source == "brief"
    assert len(after.documents) == 2 and after.has_corrigendum is True
    fields = [c.field for c in after.change_history]
    assert "documents_count" in fields and "closing_at" in fields
    assert "estimated_value_inr" not in fields  # carrying an amount over is not a change


async def test_an_unchanged_scrape_only_touches_the_seen_time():
    repo, collection = _repo()
    tender = make_tender()
    await repo.upsert(tender)
    await repo.apply_brief(tender.id, ai_fields={"summary": "s"}, amounts={"emd_inr": 5})
    again = tender.model_copy(update={"last_seen_at": NOW + timedelta(hours=1)})
    assert await repo.upsert(again) == "unchanged"
    kept = _doc_to_tender(collection.docs[tender.id])
    assert kept.ai.summary == "s" and kept.emd_inr == 5.0
    assert kept.last_seen_at == NOW + timedelta(hours=1)


async def test_a_missing_tender_gets_no_brief_fields():
    repo, _ = _repo()
    assert await repo.apply_brief("tnd_missing", ai_fields={"summary": "x"}, amounts={}) == {}
