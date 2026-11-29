"""Service coordinating admin scrape triggers with per-source concurrency locks."""

from __future__ import annotations

import asyncio

from pnc_bidding.core.exceptions import ConflictError
from pnc_bidding.db.repositories import ScrapeRunRepository, TenderRepository
from pnc_bidding.domain.models import ScrapeRun, SourceId
from pnc_bidding.scraper.runner import ScrapeOrchestrator


class ScrapeService:
    """Prevents overlapping scrapes for the same source and exposes run history."""

    def __init__(
        self,
        *,
        orchestrator: ScrapeOrchestrator,
        runs_repo: ScrapeRunRepository,
        tenders_repo: TenderRepository,
    ) -> None:
        self._orchestrator = orchestrator
        self._runs = runs_repo
        self._tenders = tenders_repo
        self._locks: dict[SourceId, asyncio.Lock] = {}

    def _lock_for(self, source: SourceId) -> asyncio.Lock:
        lock = self._locks.get(source)
        if lock is None:
            lock = asyncio.Lock()
            self._locks[source] = lock
        return lock

    async def trigger_source(
        self,
        source: SourceId,
        *,
        max_pages: int | None = None,
        fetch_details: bool | None = None,
    ) -> ScrapeRun:
        lock = self._lock_for(source)
        if lock.locked():
            raise ConflictError(f"A scrape is already running for source '{source.value}'.")
        async with lock:
            return await self._orchestrator.run_source(
                source,
                max_pages=max_pages,
                fetch_details=fetch_details,
            )

    async def trigger_all_enabled(
        self,
        *,
        max_pages: int | None = None,
        fetch_details: bool | None = None,
    ) -> list[ScrapeRun]:
        return await self._orchestrator.run_all_enabled(
            max_pages=max_pages,
            fetch_details=fetch_details,
        )

    async def list_runs(
        self,
        *,
        source: SourceId | None = None,
        limit: int = 20,
    ) -> list[ScrapeRun]:
        return await self._runs.list_recent(source=source, limit=limit)

    async def expire_stale_tenders(self) -> int:
        return await self._tenders.mark_expired()
