"""Shared pytest fixtures and lightweight in-memory repository fakes for isolated API tests."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Literal

import pytest
from httpx import ASGITransport, AsyncClient
from pydantic import SecretStr

from pnc_bidding.api.deps import (
    get_app_settings,
    get_db_manager,
    get_scrape_service,
    get_tender_service,
)
from pnc_bidding.app import create_app
from pnc_bidding.core.config import Settings
from pnc_bidding.db.repositories.tenders import TenderQuery
from pnc_bidding.domain.classifier import SUBCATEGORY_CATALOG, get_subcategory_label
from pnc_bidding.domain.models import (
    ScrapeRun,
    ScrapeRunStatus,
    SourceId,
    Tender,
    TenderStatus,
    compute_tender_status,
)
from pnc_bidding.scraper.registry import ScraperRegistry
from pnc_bidding.scraper.sources.nhidcl.parser import parse_nhidcl_detail, parse_nhidcl_listing
from pnc_bidding.scraper.sources.nhidcl.scraper import build_nhidcl_tender
from pnc_bidding.services.tender_service import TenderService

FIXTURES = Path(__file__).resolve().parent / "fixtures"


class FakeDbManager:
    def __init__(self, healthy: bool = True) -> None:
        self.healthy = healthy

    async def ping(self) -> bool:
        return self.healthy


class InMemoryTenderRepository:
    """In-memory fake matching TenderRepository's async interface for fast API tests."""

    def __init__(self, tenders: list[Tender]) -> None:
        self._items = {t.id: t for t in tenders}

    async def get_by_id(self, tender_id: str) -> Tender | None:
        if tender_id in self._items:
            return self._items[tender_id]
        for t in self._items.values():
            if t.portal_tender_id == tender_id:
                return t
        return None

    async def search(
        self,
        query: TenderQuery,
        *,
        now: datetime | None = None,
    ) -> tuple[list[Tender], int]:
        ref = now or datetime.now(UTC)
        matched: list[Tender] = []
        for t in self._items.values():
            live_status = compute_tender_status(t.closing_at, now=ref)
            if query.status == "active" and live_status != TenderStatus.ACTIVE:
                continue
            if query.status == "expired" and live_status != TenderStatus.EXPIRED:
                continue
            if query.road_only and not t.is_road_related:
                continue
            if query.source and t.source != query.source:
                continue
            if query.state and (t.state or "").lower() != query.state.lower():
                continue
            if query.subcategory and query.subcategory not in t.subcategories:
                continue
            if query.has_corrigendum is not None and t.has_corrigendum != query.has_corrigendum:
                continue
            if query.q:
                needle = query.q.lower()
                hay = " ".join(
                    filter(None, [t.title, t.portal_tender_id, t.organization, t.state])
                ).lower()
                if needle not in hay:
                    continue
            matched.append(t)

        if query.sort == "closing_soon":
            matched.sort(key=lambda x: x.closing_at or datetime.max.replace(tzinfo=UTC))
        elif query.sort == "closing_latest":
            matched.sort(
                key=lambda x: x.closing_at or datetime.min.replace(tzinfo=UTC),
                reverse=True,
            )
        else:
            matched.sort(key=lambda x: x.portal_updated_at, reverse=True)

        total = len(matched)
        start = (query.page - 1) * query.page_size
        return matched[start : start + query.page_size], total

    async def get_filter_facets(
        self,
        *,
        road_only: bool = True,
        status: Literal["active", "expired", "all"] = "active",
        now: datetime | None = None,
    ) -> dict[str, Any]:
        items, _ = await self.search(
            TenderQuery(status=status, road_only=road_only, page=1, page_size=500),
            now=now,
        )
        states: dict[str, int] = {}
        sources: dict[str, int] = {}
        orgs: dict[str, int] = {}
        for t in items:
            if t.state:
                states[t.state] = states.get(t.state, 0) + 1
            sources[t.source.value] = sources.get(t.source.value, 0) + 1
            orgs[t.organization] = orgs.get(t.organization, 0) + 1
        return {
            "states": [{"value": k, "count": v} for k, v in sorted(states.items())],
            "cities": [],
            "sources": [{"value": k, "count": v} for k, v in sorted(sources.items())],
            "organizations": [{"value": k, "count": v} for k, v in sorted(orgs.items())],
            "value_min_inr": None,
            "value_max_inr": None,
            "closing_min": min((t.closing_at for t in items if t.closing_at), default=None),
            "closing_max": max((t.closing_at for t in items if t.closing_at), default=None),
        }

    async def get_category_counts(
        self,
        *,
        status: Literal["active", "expired", "all"] = "active",
        now: datetime | None = None,
    ) -> list[dict[str, Any]]:
        items, _ = await self.search(
            TenderQuery(status=status, road_only=True, page=1, page_size=500),
            now=now,
        )
        counts: dict[str, int] = {}
        for t in items:
            for sc in t.subcategories:
                counts[sc] = counts.get(sc, 0) + 1
        rows = [
            {"slug": slug, "label": get_subcategory_label(slug), "count": counts.get(slug, 0)}
            for slug in SUBCATEGORY_CATALOG
        ]
        rows.sort(key=lambda x: (-x["count"], x["label"]))
        return rows

    async def get_stats(
        self,
        *,
        road_only: bool = True,
        now: datetime | None = None,
    ) -> dict[str, Any]:
        ref = now or datetime.now(UTC)
        all_items, _ = await self.search(
            TenderQuery(status="all", road_only=road_only, page=1, page_size=500), now=ref
        )
        active = [
            t
            for t in all_items
            if compute_tender_status(t.closing_at, now=ref) == TenderStatus.ACTIVE
        ]
        expired = [
            t
            for t in all_items
            if compute_tender_status(t.closing_at, now=ref) == TenderStatus.EXPIRED
        ]
        closing_7d = [t for t in active if t.closing_at and t.closing_at <= ref + timedelta(days=7)]
        return {
            "total_tenders": len(all_items),
            "active_tenders": len(active),
            "expired_tenders": len(expired),
            "closing_today": 0,
            "closing_within_7_days": len(closing_7d),
            "updated_today": len(all_items),
            "active_with_corrigendum": sum(1 for t in active if t.has_corrigendum),
            "active_by_source": {"nhidcl": len(active)} if active else {},
        }

    async def mark_expired(self, *, now: datetime | None = None) -> int:
        return 1


class InMemoryRunRepository:
    def __init__(self, runs: list[ScrapeRun] | None = None) -> None:
        self._runs = list(runs or [])

    async def list_recent(
        self, *, source: SourceId | None = None, limit: int = 20
    ) -> list[ScrapeRun]:
        rows = [r for r in self._runs if source is None or r.source == source]
        return rows[:limit]

    async def latest_by_source(self) -> dict[SourceId, ScrapeRun]:
        out: dict[SourceId, ScrapeRun] = {}
        for r in self._runs:
            out.setdefault(r.source, r)
        return out


class FakeScrapeService:
    def __init__(self, runs_repo: InMemoryRunRepository, tenders_repo: InMemoryTenderRepository):
        self._runs = runs_repo
        self._tenders = tenders_repo

    async def trigger_source(self, source: SourceId, **_kwargs) -> ScrapeRun:
        return ScrapeRun(
            run_id="run_test123",
            source=source,
            status=ScrapeRunStatus.COMPLETED,
            started_at=datetime.now(UTC),
            finished_at=datetime.now(UTC),
            pages_fetched=2,
            tenders_found=9,
            tenders_inserted=9,
        )

    async def trigger_all_enabled(self, **_kwargs) -> list[ScrapeRun]:
        return [await self.trigger_source(SourceId.NHIDCL)]

    async def list_runs(
        self, *, source: SourceId | None = None, limit: int = 20
    ) -> list[ScrapeRun]:
        return await self._runs.list_recent(source=source, limit=limit)

    async def expire_stale_tenders(self) -> int:
        return await self._tenders.mark_expired()


@pytest.fixture()
def sample_tenders() -> list[Tender]:
    list_html = (FIXTURES / "nhidcl_list_p0.html").read_text(encoding="utf-8")
    detail_html = (FIXTURES / "nhidcl_detail.html").read_text(encoding="utf-8")
    page = parse_nhidcl_listing(list_html)
    detail0 = parse_nhidcl_detail(detail_html)
    now = datetime.now(UTC)
    tenders: list[Tender] = []
    for idx, row in enumerate(page.rows):
        tenders.append(build_nhidcl_tender(row, detail0 if idx == 0 else None, now=now))
    return tenders


@pytest.fixture()
def test_settings() -> Settings:
    return Settings(
        app_env="test",
        mongodb_uri=SecretStr("mongodb://localhost:27017"),
        mongodb_db="pnc_test",
        admin_api_key=SecretStr("test-secret-key"),
    )


@pytest.fixture()
async def api_client(sample_tenders: list[Tender], test_settings: Settings):
    app = create_app(test_settings, connect_db=False)
    tenders_repo = InMemoryTenderRepository(sample_tenders)
    runs_repo = InMemoryRunRepository(
        [
            ScrapeRun(
                run_id="run_seed01",
                source=SourceId.NHIDCL,
                status=ScrapeRunStatus.COMPLETED,
                started_at=datetime.now(UTC),
                finished_at=datetime.now(UTC),
                pages_fetched=10,
                tenders_found=len(sample_tenders),
                tenders_inserted=len(sample_tenders),
            )
        ]
    )
    tender_service = TenderService(
        tenders_repo=tenders_repo,  # type: ignore[arg-type]
        runs_repo=runs_repo,  # type: ignore[arg-type]
        registry=ScraperRegistry(),
    )
    scrape_service = FakeScrapeService(runs_repo, tenders_repo)
    db_manager = FakeDbManager(healthy=True)

    app.dependency_overrides[get_app_settings] = lambda: test_settings
    app.dependency_overrides[get_db_manager] = lambda: db_manager
    app.dependency_overrides[get_tender_service] = lambda: tender_service
    app.dependency_overrides[get_scrape_service] = lambda: scrape_service

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://testserver") as client:
        yield client
