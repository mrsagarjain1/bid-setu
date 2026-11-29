"""Read-focused business service for tenders, facets, categories, stats, and sources."""

from __future__ import annotations

import math
from datetime import UTC, datetime
from typing import Literal

from pnc_bidding.core.exceptions import NotFoundError
from pnc_bidding.db.repositories import ScrapeRunRepository, TenderQuery, TenderRepository
from pnc_bidding.domain.models import ScrapeRun, Tender
from pnc_bidding.scraper.base import SourceDescriptor
from pnc_bidding.scraper.registry import ScraperRegistry


class TenderService:
    """Handles tender queries and portal metadata aggregation for API routes."""

    def __init__(
        self,
        *,
        tenders_repo: TenderRepository,
        runs_repo: ScrapeRunRepository,
        registry: ScraperRegistry,
    ) -> None:
        self._tenders = tenders_repo
        self._runs = runs_repo
        self._registry = registry

    async def list_tenders(
        self,
        query: TenderQuery,
        *,
        now: datetime | None = None,
    ) -> tuple[list[Tender], int, int]:
        ref = now or datetime.now(UTC)
        items, total = await self._tenders.search(query, now=ref)
        total_pages = math.ceil(total / query.page_size) if total > 0 else 0
        return items, total, total_pages

    async def get_tender(self, tender_id: str) -> Tender:
        tender = await self._tenders.get_by_id(tender_id)
        if tender is None:
            raise NotFoundError(f"Tender not found: {tender_id}")
        return tender

    async def get_filters(
        self,
        *,
        road_only: bool = True,
        status: Literal["active", "expired", "all"] = "active",
        now: datetime | None = None,
    ) -> dict:
        ref = now or datetime.now(UTC)
        facets = await self._tenders.get_filter_facets(road_only=road_only, status=status, now=ref)
        categories = await self._tenders.get_category_counts(status=status, now=ref)
        facets["subcategories"] = categories
        return facets

    async def get_categories(
        self,
        *,
        status: Literal["active", "expired", "all"] = "active",
        now: datetime | None = None,
    ) -> list[dict]:
        return await self._tenders.get_category_counts(status=status, now=now or datetime.now(UTC))

    async def get_stats(
        self,
        *,
        road_only: bool = True,
        now: datetime | None = None,
    ) -> dict:
        return await self._tenders.get_stats(road_only=road_only, now=now or datetime.now(UTC))

    async def list_sources(self) -> list[tuple[SourceDescriptor, ScrapeRun | None]]:
        descriptors = self._registry.list_descriptors()
        latest_runs = await self._runs.latest_by_source()
        return [(desc, latest_runs.get(desc.source)) for desc in descriptors]
