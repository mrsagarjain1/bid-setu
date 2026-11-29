"""Everything the repositories store must be encodable by the real BSON library.

A value MongoDB cannot store (a plain `date`, a set, a model object) would only fail in
production, so these tests encode and decode each stored shape without needing a server.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import bson

from bid_setu.brief.facts import build_corrigenda, build_facts, count_sources
from bid_setu.brief.render import build_search_text, render_five_line, render_one_page
from bid_setu.brief.schemas import RawCore, RawCorrigenda
from bid_setu.brief.timeline import build_timeline
from bid_setu.brief.verify import DocumentText, SourceVerifier
from bid_setu.db.indexes import (
    CHUNKS_VECTOR_INDEX,
    EMBEDDING_MODEL,
    chunk_vector_index_definition,
)
from bid_setu.db.repositories.chunks import _chunk_to_doc, _doc_to_hit
from bid_setu.db.repositories.documents import _doc_to_record, _record_to_doc
from bid_setu.db.repositories.tenders import _doc_to_tender, _tender_to_doc, merge_preserved_fields
from bid_setu.domain.brief import TenderBrief
from bid_setu.domain.documents import IngestRun
from bid_setu.ingest.service import build_chunks
from fakes import make_tender
from gold_docs import build_gold_records, core_reply, corrigenda_reply


def _round_trip(document: dict) -> dict:
    return bson.decode(bson.encode(document))


def _brief() -> TenderBrief:
    tender, records, pages = build_gold_records()
    by_doc = {r.id: {p.page_no: p.text for p in pages if p.doc_id == r.id} for r in records}
    verifier = SourceVerifier(
        [
            DocumentText(f"D{i}", r.id, r.kind, r.label, r.url, by_doc[r.id])
            for i, r in enumerate(records, start=1)
        ]
    )
    facts = build_facts(RawCore.model_validate(core_reply()), verifier)
    corrigenda = build_corrigenda(RawCorrigenda.model_validate(corrigenda_reply()), verifier)
    timeline = build_timeline(facts, corrigenda)
    total, verified = count_sources(facts, corrigenda)
    return TenderBrief(
        tender_id=tender.id,
        generated_at=datetime(2026, 11, 29, 12, 0, tzinfo=UTC),
        model="fake",
        prompt_version="v",
        input_signature="sig",
        facts=facts,
        corrigenda=corrigenda,
        timeline=timeline,
        five_line=render_five_line(tender, facts, timeline),
        one_page_markdown=render_one_page(tender, facts, timeline, []),
        search_text=build_search_text(tender, facts, corrigenda),
        facts_total=total,
        facts_verified=verified,
    )


def test_document_records_encode_and_come_back_the_same():
    _, records, _ = build_gold_records()
    for record in records:
        stored = _round_trip(_record_to_doc(record))
        assert stored["_id"] == record.id and "id" not in stored
        restored = _doc_to_record(stored)
        # BSON keeps datetimes to the millisecond (and decodes them as naive UTC unless the
        # client is tz_aware, which DatabaseManager sets), so compare everything else exactly.
        times = {"first_seen_at", "updated_at", "downloaded_at", "processed_at"}
        assert restored.model_dump(exclude=times) == record.model_dump(exclude=times)
        assert abs(restored.first_seen_at.replace(tzinfo=UTC) - record.first_seen_at) < timedelta(
            milliseconds=1
        )


def test_chunks_encode_and_come_back_as_search_hits():
    tender, records, pages = build_gold_records()
    rfp = next(r for r in records if r.label == "RFP")
    chunks = build_chunks(
        tender,
        rfp,
        [p for p in pages if p.doc_id == rfp.id],
        max_words=500,
        overlap_words=100,
        batch_id="b1",
    )
    assert chunks
    stored = _round_trip(_chunk_to_doc(chunks[0]))
    assert stored["_id"] == chunks[0].id and stored["embed_text"].startswith("Tender:")
    stored["score"] = 0.5
    hit = _doc_to_hit(stored)
    assert (hit.id, hit.doc_kind, hit.page_start, hit.score) == (chunks[0].id, rfp.kind, 1, 0.5)


def test_the_brief_is_stored_as_json_with_a_real_datetime_and_loads_back():
    brief = _brief()
    document = brief.model_dump(mode="json")
    document["_id"] = brief.tender_id
    document["generated_at"] = brief.generated_at
    stored = _round_trip(document)
    stored.pop("_id")
    restored = TenderBrief.model_validate(stored)
    assert restored.facts.estimated_cost.value_inr == 35_675_100_000
    assert restored.timeline.bid_due_extensions == 3
    assert restored.facts_total == brief.facts_total
    assert restored.timeline.get(restored.timeline.events[0].event) is not None


def test_the_brief_model_has_no_value_bson_would_reject():
    # model_dump in python mode keeps `date` objects, which BSON cannot store; the repository
    # must therefore use the JSON form, as it does.
    brief = _brief()
    issued = [c.issued_on for c in brief.corrigenda]
    assert any(issued)
    try:
        bson.encode(brief.model_dump(mode="python"))
    except bson.errors.InvalidDocument:
        pass
    else:  # pragma: no cover - if BSON ever learns dates, this guard can go
        raise AssertionError("expected BSON to reject datetime.date")
    bson.encode({**brief.model_dump(mode="json"), "_id": "x"})


def test_ingest_runs_and_tenders_with_brief_fields_encode():
    run = IngestRun(run_id="ing_1", tender_ids=["a", "b"], tenders_total=2, errors=["x"])
    assert _round_trip(run.model_dump(mode="python"))["run_id"] == "ing_1"

    tender = make_tender(documents=[])
    stored = _round_trip(_tender_to_doc(tender))
    merged = merge_preserved_fields(
        {
            **stored,
            "ai": {"summary": "s", "brief_generated_at": datetime(2026, 11, 29, tzinfo=UTC)},
        },
        _tender_to_doc(tender),
    )
    assert _doc_to_tender(_round_trip(merged)).ai.summary == "s"


def test_the_vector_index_definition_is_what_atlas_expects():
    definition = chunk_vector_index_definition()
    fields = {f["path"]: f for f in definition["fields"]}
    assert fields["embed_text"] == {
        "type": "autoEmbed",
        "modality": "text",
        "path": "embed_text",
        "model": EMBEDDING_MODEL,
    }
    assert fields["tender_id"]["type"] == "filter" and fields["doc_kind"]["type"] == "filter"
    assert CHUNKS_VECTOR_INDEX == "tender_chunks_vector"
    bson.encode(definition)


def test_the_regular_index_models_are_well_formed():
    from pymongo import TEXT, IndexModel

    chunk_text = IndexModel(
        [("text", TEXT), ("heading", TEXT)],
        name="idx_chunk_text",
        weights={"heading": 3, "text": 1},
        default_language="english",
    ).document
    assert chunk_text["name"] == "idx_chunk_text"
    assert chunk_text["weights"] == {"heading": 3, "text": 1}
    assert chunk_text["default_language"] == "english"
    bson.encode(chunk_text)
