"""API v1 integration tests using httpx AsyncClient over FastAPI ASGI."""

import pytest
from httpx import AsyncClient


@pytest.mark.asyncio
async def test_health_endpoint(api_client: AsyncClient):
    res = await api_client.get("/api/v1/health")
    assert res.status_code == 200
    body = res.json()
    assert body["status"] == "ok"
    assert body["database"] == "connected"


@pytest.mark.asyncio
async def test_list_tenders_defaults_to_active_road_only(api_client: AsyncClient):
    res = await api_client.get("/api/v1/tenders")
    assert res.status_code == 200
    body = res.json()
    items = body["items"]
    assert len(items) > 0
    assert all(item["status"] == "active" for item in items)
    assert all(item["is_road_related"] is True for item in items)
    assert body["pagination"]["page"] == 1
    assert body["pagination"]["total"] == len(items)


@pytest.mark.asyncio
async def test_list_tenders_filters_by_state_and_keyword(api_client: AsyncClient):
    res = await api_client.get(
        "/api/v1/tenders", params={"state": "Arunachal Pradesh", "q": "NH-913"}
    )
    assert res.status_code == 200
    items = res.json()["items"]
    assert len(items) == 1
    assert items[0]["portal_tender_id"] == "2026_NHIDC_926968_1"
    assert items[0]["has_corrigendum"] is True
    assert items[0]["document_count"] == 4


@pytest.mark.asyncio
async def test_list_tenders_can_include_non_road_and_expired(api_client: AsyncClient):
    res_all = await api_client.get(
        "/api/v1/tenders", params={"status": "all", "road_only": "false"}
    )
    assert res_all.status_code == 200
    assert res_all.json()["pagination"]["total"] == 9

    res_exp = await api_client.get("/api/v1/tenders", params={"status": "expired"})
    assert res_exp.status_code == 200
    assert res_exp.json()["pagination"]["total"] >= 1
    assert all(item["status"] == "expired" for item in res_exp.json()["items"])


@pytest.mark.asyncio
async def test_tender_detail_and_not_found(api_client: AsyncClient):
    list_res = await api_client.get("/api/v1/tenders", params={"q": "926968"})
    tender_id = list_res.json()["items"][0]["id"]

    detail_res = await api_client.get(f"/api/v1/tenders/{tender_id}")
    assert detail_res.status_code == 200
    detail = detail_res.json()
    assert detail["id"] == tender_id
    assert detail["external_node_id"] == "7704"
    assert len(detail["documents"]) == 4
    assert "text_for_ai" in detail and "NH-913" in detail["text_for_ai"]

    missing = await api_client.get("/api/v1/tenders/tnd_doesnotexist")
    assert missing.status_code == 404
    assert missing.json()["error"]["code"] == "not_found"


@pytest.mark.asyncio
async def test_metadata_endpoints_filters_categories_stats_sources(api_client: AsyncClient):
    filters = await api_client.get("/api/v1/filters")
    assert filters.status_code == 200
    assert len(filters.json()["states"]) > 0
    assert len(filters.json()["subcategories"]) > 0

    cats = await api_client.get("/api/v1/categories")
    assert cats.status_code == 200
    assert any(c["slug"] == "highway-construction" and c["count"] >= 1 for c in cats.json())

    stats = await api_client.get("/api/v1/stats")
    assert stats.status_code == 200
    assert stats.json()["active_tenders"] >= 1

    sources = await api_client.get("/api/v1/sources")
    assert sources.status_code == 200
    source_ids = {s["source"] for s in sources.json()}
    assert {"nhidcl", "pmgsy", "nhai", "morth"} <= source_ids


@pytest.mark.asyncio
async def test_admin_endpoints_enforce_api_key(api_client: AsyncClient):
    unauth = await api_client.post("/api/v1/admin/scrape/nhidcl")
    assert unauth.status_code == 401

    wrong = await api_client.post("/api/v1/admin/scrape/nhidcl", headers={"X-API-Key": "wrong"})
    assert wrong.status_code == 401

    ok = await api_client.post(
        "/api/v1/admin/scrape/nhidcl",
        headers={"X-API-Key": "test-secret-key"},
    )
    assert ok.status_code == 200
    assert ok.json()["status"] == "completed"

    runs = await api_client.get("/api/v1/admin/runs", headers={"X-API-Key": "test-secret-key"})
    assert runs.status_code == 200
    assert len(runs.json()) >= 1
