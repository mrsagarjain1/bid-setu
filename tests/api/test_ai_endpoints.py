"""The brief, timeline, calendar, documents, ask, search and ingest endpoints."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from typing import Any

from bid_setu.api.schemas.tenders import TenderCardResponse, describe_change
from bid_setu.domain.models import DocumentKind
from conftest import API_KEY  # tests/api/conftest.py
from fakes import make_record, make_tender


def _tender_url(env: Any, suffix: str = "") -> str:
    return f"/api/v1/tenders/{env.tender.id}{suffix}"


async def _make_brief(env: Any, **body: Any):
    return await env.client.post(_tender_url(env, "/brief"), headers=API_KEY, json=body or None)


# ----------------------------------------------------------------------------- documents


async def test_documents_endpoint_lists_status_without_exposing_local_paths(ai):
    res = await ai.client.get(_tender_url(ai, "/documents"))
    assert res.status_code == 200
    rows = res.json()
    assert [r["label"] for r in rows][:2] == ["NIT", "RFP"]
    assert rows[0]["status"] == "chunked" and rows[0]["page_count"] == 2
    assert {"ocr_page_count", "unread_page_count", "chunk_count", "url"} <= set(rows[0])
    assert "local_path" not in rows[0] and "content_sha256" not in rows[0]
    assert (await ai.client.get("/api/v1/tenders/tnd_missing/documents")).status_code == 404


async def test_documents_can_be_found_by_the_portal_tender_id(ai):
    res = await ai.client.get("/api/v1/tenders/2026_NHIDC_925785_1/documents")
    assert res.status_code == 200 and len(res.json()) == 6


# ----------------------------------------------------------------------------- brief


async def test_brief_is_not_ready_until_it_has_been_made(ai):
    res = await ai.client.get(_tender_url(ai, "/brief"))
    body = res.json()
    assert res.status_code == 200 and body["status"] == "not_ready"
    assert "not been made" in body["message"] and "five_line" not in body


async def test_making_a_brief_needs_the_admin_key(ai):
    assert (await ai.client.post(_tender_url(ai, "/brief"))).status_code == 401
    wrong = await ai.client.post(_tender_url(ai, "/brief"), headers={"X-API-Key": "nope"})
    assert wrong.status_code == 401
    assert ai.llm.calls == []


async def test_a_brief_made_with_the_key_comes_back_in_full(ai):
    res = await _make_brief(ai)
    body = res.json()
    assert res.status_code == 200 and body["status"] == "ready" and body["size"] == "full"
    assert body["five_line"].startswith("Singhpora-Vailoo twin tube tunnel")
    assert body["facts"]["estimated_cost"]["value_inr"] == 35_675_100_000
    assert body["facts"]["estimated_cost"]["source"]["doc_label"] == "NIT"
    assert body["facts_total"] > body["facts_verified"]
    assert len(body["documents"]) == 6 and len(body["corrigenda"]) == 4
    assert body["full_markdown"].startswith("# ") and "## Corrigenda" in body["full_markdown"]


async def test_the_three_sizes_return_more_and_more(ai):
    await _make_brief(ai)
    five = (await ai.client.get(_tender_url(ai, "/brief?size=five_line"))).json()
    page = (await ai.client.get(_tender_url(ai, "/brief?size=one_page"))).json()
    full = (await ai.client.get(_tender_url(ai, "/brief?size=full"))).json()

    assert set(five) >= {"five_line", "status", "generated_at"}
    assert not {"one_page_markdown", "timeline", "facts", "watch_outs"} & set(five)
    assert {"one_page_markdown", "timeline", "watch_outs"} <= set(page) and "facts" not in page
    assert {"facts", "corrigenda", "documents", "full_markdown"} <= set(full)
    assert page["one_page_markdown"] == full["one_page_markdown"]


async def test_the_default_size_is_the_one_page_brief_and_a_bad_size_is_rejected(ai):
    await _make_brief(ai)
    default = (await ai.client.get(_tender_url(ai, "/brief"))).json()
    assert default["size"] == "one_page" and "one_page_markdown" in default
    assert (await ai.client.get(_tender_url(ai, "/brief?size=huge"))).status_code == 422


async def test_facts_that_failed_the_quote_check_are_hidden_unless_asked_for(ai):
    await _make_brief(ai)
    hidden = (await ai.client.get(_tender_url(ai, "/brief?size=full"))).json()
    shown = (
        await ai.client.get(_tender_url(ai, "/brief?size=full&include_unverified=true"))
    ).json()
    assert all(t["source"]["verified"] for t in hidden["facts"]["terms"])
    assert [t["kind"] for t in hidden["facts"]["terms"]] == ["performance_security"]
    assert "liquidated_damages" in [t["kind"] for t in shown["facts"]["terms"]]
    assert (
        all(e["source"]["verified"] for e in hidden["facts"]["eligibility"])
        and len(shown["facts"]["eligibility"]) == 2
    )


async def test_a_brief_goes_stale_when_a_new_document_is_read(ai):
    await _make_brief(ai)
    extra, extra_pages = make_record(
        ai.tender,
        kind=DocumentKind.CORRIGENDUM,
        label="Corrigendum No. 5",
        pages=["CORRIGENDUM NO. 5. The BID Due Date is extended."],
        order_index=40,
        corrigendum_no=5,
    )
    ai.documents.items[extra.id] = extra
    ai.pages.add(extra_pages)
    body = (await ai.client.get(_tender_url(ai, "/brief?size=five_line"))).json()
    assert body["status"] == "stale" and "Make the brief again" in body["message"]


async def test_the_same_brief_is_returned_when_nothing_changed_and_force_remakes_it(ai):
    await _make_brief(ai)
    calls = len(ai.llm.calls)
    await _make_brief(ai)
    assert len(ai.llm.calls) == calls
    await ai.client.post(_tender_url(ai, "/brief"), headers=API_KEY, json={"force": True})
    assert len(ai.llm.calls) == calls + 2


async def test_making_a_brief_before_the_documents_are_read_explains_what_to_do(ai_unread):
    res = await _make_brief(ai_unread)
    assert res.status_code == 422 and res.json()["error"]["code"] == "validation_error"
    assert "Read its documents first" in res.json()["error"]["message"]


async def test_making_a_brief_without_a_model_key_says_so(ai_no_key):
    res = await _make_brief(ai_no_key)
    assert res.status_code == 503 and res.json()["error"]["code"] == "llm_not_configured"


async def test_reading_a_stored_brief_does_not_need_a_key_or_the_model(ai):
    await _make_brief(ai)
    calls = len(ai.llm.calls)
    assert (await ai.client.get(_tender_url(ai, "/brief"))).status_code == 200
    assert (await ai.client.get(_tender_url(ai, "/timeline"))).status_code == 200
    assert len(ai.llm.calls) == calls


# ----------------------------------------------------------------------------- timeline


async def test_timeline_before_a_brief_comes_from_the_portal_dates(ai):
    body = (await ai.client.get(_tender_url(ai, "/timeline"))).json()
    assert body["source"] == "portal" and body["status"] == "not_ready"
    assert "portal page only" in body["message"]
    events = {e["event"]: e for e in body["timeline"]["events"]}
    assert set(events) == {"bid_due"} and events["bid_due"]["has_time"] is False


async def test_timeline_after_a_brief_has_every_corrigendum_applied(ai):
    await _make_brief(ai)
    body = (await ai.client.get(_tender_url(ai, "/timeline"))).json()
    assert body["source"] == "brief" and body["status"] == "ready" and body["message"] is None
    timeline = body["timeline"]
    due = next(e for e in timeline["events"] if e["event"] == "bid_due")
    assert due["changed"] is True and len(due["changes"]) == 3
    assert due["current_at"].startswith("2026-12-10T05:30:00") and due["original_at"].startswith(
        "2026-10-25"
    )
    assert timeline["bid_due_extensions"] == 3 and timeline["bid_due_extended_days"] == 46
    assert {c["event"] for c in timeline["conflicts"]} == {"bid_due", "technical_opening"}


# ----------------------------------------------------------------------------- calendar


async def test_calendar_downloads_as_an_ics_file(ai):
    await _make_brief(ai)
    res = await ai.client.get(_tender_url(ai, "/calendar.ics"))
    assert res.status_code == 200
    assert res.headers["content-type"].startswith("text/calendar")
    assert (
        res.headers["content-disposition"]
        == 'attachment; filename="bid-setu-2026_NHIDC_925785_1.ics"'
    )
    text = res.text
    assert text.startswith("BEGIN:VCALENDAR\r\n") and text.rstrip().endswith("END:VCALENDAR")
    # queries, pre-bid, reply, bid due, physical submission, opening (no bid-document request date)
    assert text.count("BEGIN:VEVENT") == 6 and "DTSTART:20261210T053000Z" in text
    assert "SUMMARY:Bid due: Singhpora-Vailoo twin tube tunnel" in text


async def test_calendar_before_a_brief_uses_the_portal_date(ai):
    res = await ai.client.get(_tender_url(ai, "/calendar.ics"))
    assert res.status_code == 200 and res.text.count("BEGIN:VEVENT") == 1
    assert "DTSTART;VALUE=DATE:20261210" in res.text  # the portal gives a day, not a reliable time


async def test_calendar_with_no_dates_at_all_is_not_found(ai):
    bare = make_tender(portal_id="2026_BARE_1").model_copy(update={"closing_at": None})
    ai.tenders.items[bare.id] = bare
    res = await ai.client.get(f"/api/v1/tenders/{bare.id}/calendar.ics")
    assert res.status_code == 404 and "No dates" in res.json()["error"]["message"]


# ----------------------------------------------------------------------------- ask and search


async def test_ask_needs_the_admin_key(ai):
    body = {"question": "What is the bid security?"}
    assert (await ai.client.post(_tender_url(ai, "/ask"), json=body)).status_code == 401
    assert (await ai.client.post("/api/v1/ask", json=body)).status_code == 401
    assert (
        await ai.client.post("/api/v1/search", json={"query": "bid security"})
    ).status_code == 401


async def test_ask_about_one_tender_returns_the_answer_with_citations(ai):
    def reply(_system: str, user: str) -> dict[str, Any]:
        ref = next(
            line[1 : line.index("]")]
            for line in user.splitlines()
            if line.startswith("[S") and "SECTION-7" in user.split(line, 1)[1][:2000]
        )
        return {
            "found": True,
            "claims": [
                {
                    "text": "The bid is due on 25.10.2026 at 11:00 hrs (before any corrigendum).",
                    "evidence": [
                        {"source": ref, "quote": "BID Due Date 25.10.2026, up to 1100 Hrs"}
                    ],
                }
            ],
        }

    ai.llm.scripts["ask"].append(reply)
    res = await ai.client.post(
        _tender_url(ai, "/ask"), headers=API_KEY, json={"question": "When are bids due?"}
    )
    body = res.json()
    assert res.status_code == 200 and body["found"] is True
    assert body["citations"][0]["doc_label"] == "RFP" and body["citations"][0]["page"] == 3
    assert body["answer_markdown"].endswith("[1]")
    assert body["scope_tender_ids"] == [ai.tender.id]


async def test_ask_across_tenders_and_input_validation(ai):
    ai.llm.scripts["ask"].append(
        {"found": False, "claims": [], "not_found_note": "The passages do not say."}
    )
    res = await ai.client.post(
        "/api/v1/ask",
        headers=API_KEY,
        json={"question": "Is a site visit mandatory?", "tender_ids": ["2026_NHIDC_925785_1"]},
    )
    assert res.status_code == 200 and res.json()["found"] is False
    short = await ai.client.post("/api/v1/ask", headers=API_KEY, json={"question": "hi"})
    assert short.status_code == 422
    unknown = await ai.client.post(
        _tender_url(ai).replace(ai.tender.id, "tnd_missing") + "/ask",
        headers=API_KEY,
        json={"question": "bid security?"},
    )
    assert unknown.status_code == 404


async def test_ask_without_a_model_key_is_a_clear_503(ai_no_key):
    res = await ai_no_key.client.post(
        "/api/v1/ask", headers=API_KEY, json={"question": "What is the bid security?"}
    )
    assert res.status_code == 503 and res.json()["error"]["code"] == "llm_not_configured"


async def test_search_returns_passages_and_makes_no_model_call(ai):
    res = await ai.client.post(
        "/api/v1/search",
        headers=API_KEY,
        json={
            "query": "last date of request for bid document",
            "tender_ids": [ai.tender.id],
            "top_k": 3,
        },
    )
    body = res.json()
    assert res.status_code == 200 and 1 <= len(body["passages"]) <= 3
    assert body["vector_search_used"] and body["keyword_search_used"]
    assert any("BID Due Date" in p["text"] for p in body["passages"])
    assert ai.llm.calls == []


# ----------------------------------------------------------------------------- ingest admin


async def test_ingest_endpoints_need_the_admin_key(ai):
    assert (await ai.client.post("/api/v1/admin/ingest")).status_code == 401
    assert (await ai.client.get("/api/v1/admin/ingest/runs")).status_code == 401
    assert (await ai.client.get("/api/v1/admin/ingest/runs/ing_x")).status_code == 401


async def test_ingest_runs_in_the_background_and_can_be_followed(ai_unread):
    env = ai_unread
    res = await env.client.post(
        "/api/v1/admin/ingest", headers=API_KEY, json={"make_briefs": False, "limit": 5}
    )
    assert res.status_code == 202
    started = res.json()
    assert started["tenders_total"] == 1 and "tender_ids" not in started
    await asyncio.gather(*env.ingest._background)

    done = (
        await env.client.get(f"/api/v1/admin/ingest/runs/{started['run_id']}", headers=API_KEY)
    ).json()
    assert done["status"] == "completed" and done["tenders_done"] == 1
    assert done["documents_new"] >= 1 and done["chunks_written"] >= 1
    listing = (await env.client.get("/api/v1/admin/ingest/runs", headers=API_KEY)).json()
    assert [r["run_id"] for r in listing] == [started["run_id"]]
    documents = (await env.client.get(_tender_url(env, "/documents"))).json()
    assert any(d["status"] == "chunked" for d in documents)


async def test_ingest_by_tender_id_rejects_unknown_ones_and_bad_limits(ai_unread):
    env = ai_unread
    unknown = await env.client.post(
        "/api/v1/admin/ingest", headers=API_KEY, json={"tender_ids": ["nope"]}
    )
    assert unknown.status_code == 404
    assert (
        await env.client.post("/api/v1/admin/ingest", headers=API_KEY, json={"limit": 0})
    ).status_code == 422
    one = await env.client.post(
        "/api/v1/admin/ingest",
        headers=API_KEY,
        json={"tender_ids": ["2026_NHIDC_925785_1"], "make_briefs": False},
    )
    assert one.status_code == 202
    await asyncio.gather(*env.ingest._background)


async def test_a_second_ingest_while_one_is_running_is_a_conflict(ai_unread):
    env = ai_unread
    release = asyncio.Event()
    original = env.http.download_file

    async def slow(url, dest, **kwargs):
        await release.wait()
        return await original(url, dest, **kwargs)

    env.http.download_file = slow  # type: ignore[method-assign]
    first = await env.client.post(
        "/api/v1/admin/ingest", headers=API_KEY, json={"make_briefs": False}
    )
    assert first.status_code == 202
    second = await env.client.post("/api/v1/admin/ingest", headers=API_KEY, json={})
    assert second.status_code == 409 and second.json()["error"]["code"] == "conflict"
    release.set()
    await asyncio.gather(*env.ingest._background)


async def test_an_unknown_ingest_run_is_not_found(ai):
    res = await ai.client.get("/api/v1/admin/ingest/runs/ing_nope", headers=API_KEY)
    assert res.status_code == 404


# ----------------------------------------------------------------------------- docs


async def test_a_database_outage_is_a_clear_503_not_a_server_error(ai):
    from pymongo.errors import ServerSelectionTimeoutError

    async def down(*_args: Any, **_kwargs: Any):
        raise ServerSelectionTimeoutError("localhost:27017: refused")

    ai.tenders.get_by_id = down  # type: ignore[method-assign]
    res = await ai.client.get(_tender_url(ai, "/timeline"))
    assert res.status_code == 503
    body = res.json()["error"]
    assert body["code"] == "database_unavailable" and "localhost" not in body["message"]


async def test_the_openapi_schema_builds_and_lists_every_new_endpoint(ai):
    res = await ai.client.get("/openapi.json")
    assert res.status_code == 200
    paths = res.json()["paths"]
    expected = {
        "/api/v1/tenders/{tender_id}/documents": {"get"},
        "/api/v1/tenders/{tender_id}/documents/{doc_id}/file": {"get"},
        "/api/v1/tenders/{tender_id}/documents/{doc_id}/pages/{page_no}": {"get"},
        "/api/v1/tenders/{tender_id}/brief": {"get", "post"},
        "/api/v1/tenders/{tender_id}/timeline": {"get"},
        "/api/v1/tenders/{tender_id}/calendar.ics": {"get"},
        "/api/v1/tenders/{tender_id}/ask": {"post"},
        "/api/v1/ask": {"post"},
        "/api/v1/search": {"post"},
        "/api/v1/admin/ingest": {"post"},
        "/api/v1/admin/ingest/runs": {"get"},
        "/api/v1/admin/ingest/runs/{run_id}": {"get"},
    }
    for path, methods in expected.items():
        assert methods <= set(paths[path]), path
    assert (await ai.client.get("/docs")).status_code == 200


# ----------------------------------------------------------------------------- cards


def test_the_card_shows_a_changed_badge_and_the_brief_teaser():
    plain = make_tender()
    assert describe_change(plain) == (False, None)
    card = TenderCardResponse.from_domain(plain)
    assert card.changed is False and card.ai_summary is None and card.brief_ready is False
    assert card.amounts_from_documents is False

    with_corrigendum = make_tender(has_corrigendum=True)
    assert describe_change(with_corrigendum) == (True, "Corrigendum issued")

    revised = make_tender(
        closing_at=datetime(2026, 12, 10, 9, 30, tzinfo=UTC),
        original_closing_at=datetime(2026, 10, 25, 9, 30, tzinfo=UTC),
    )
    assert describe_change(revised) == (True, "Bid due date revised")

    briefed = revised.model_copy(
        update={
            "ai": revised.ai.model_copy(
                update={
                    "summary": "five lines",
                    "brief_generated_at": datetime(2026, 11, 1, tzinfo=UTC),
                    "bid_due_extensions": 3,
                    "bid_due_extended_days": 46,
                }
            ),
            "estimated_value_inr": 35_675_100_000.0,
            "amounts_source": "brief",
        }
    )
    card = TenderCardResponse.from_domain(briefed)
    assert card.change_note == "Bid due date extended 3 times (46 days in all)"
    assert card.ai_summary == "five lines" and card.brief_ready is True
    assert card.estimated_value_display == "₹ 3567.51 Cr." and card.amounts_from_documents is True


async def test_listing_cards_carry_the_new_fields(api_client):
    res = await api_client.get("/api/v1/tenders")
    first = res.json()["items"][0]
    assert {"changed", "change_note", "ai_summary", "brief_ready", "amounts_from_documents"} <= set(
        first
    )
    with_corrigendum = [i for i in res.json()["items"] if i["has_corrigendum"]]
    assert with_corrigendum and all(i["changed"] for i in with_corrigendum)
