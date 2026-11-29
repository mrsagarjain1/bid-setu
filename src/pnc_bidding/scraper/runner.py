"""Async orchestrator that runs portal scrapers and persists results to MongoDB."""

from __future__ import annotations

import asyncio
import logging
import uuid
from datetime import UTC, datetime

from pnc_bidding.core.config import Settings
from pnc_bidding.core.exceptions import ScraperBlockedError
from pnc_bidding.db.repositories import RawPageRepository, ScrapeRunRepository, TenderRepository
from pnc_bidding.domain.models import ScrapeRun, ScrapeRunStatus, SourceId
from pnc_bidding.scraper.http import PoliteHttpClient
from pnc_bidding.scraper.registry import ScraperRegistry

logger = logging.getLogger(__name__)


class ScrapeOrchestrator:
    """Coordinates scraping, raw-page archiving, tender upserts, and audit logging."""

    def __init__(
        self,
        *,
        settings: Settings,
        registry: ScraperRegistry,
        tenders_repo: TenderRepository,
        raw_pages_repo: RawPageRepository,
        runs_repo: ScrapeRunRepository,
    ) -> None:
        self._settings = settings
        self._registry = registry
        self._tenders = tenders_repo
        self._raw_pages = raw_pages_repo
        self._runs = runs_repo

    async def run_source(
        self,
        source: SourceId,
        *,
        max_pages: int | None = None,
        fetch_details: bool | None = None,
    ) -> ScrapeRun:
        """Execute a single portal scrape, persist results, and record its ScrapeRun."""
        scraper = self._registry.get(source)
        run = ScrapeRun(
            run_id=f"run_{uuid.uuid4().hex[:12]}",
            source=source,
            status=ScrapeRunStatus.RUNNING,
            started_at=datetime.now(UTC),
        )
        await self._runs.create(run)

        effective_max_pages = max_pages or self._settings.scraper_max_pages_per_source
        effective_fetch_details = (
            self._settings.scraper_fetch_details if fetch_details is None else fetch_details
        )

        try:
            async with PoliteHttpClient(self._settings) as http:
                output = await scraper.scrape(
                    http,
                    run_id=run.run_id,
                    max_pages=effective_max_pages,
                    fetch_details=effective_fetch_details,
                )

            run.pages_fetched = output.pages_fetched
            run.tenders_found = len(output.tenders)

            for raw_page in output.raw_pages:
                await self._raw_pages.save_if_changed(raw_page)

            for tender in output.tenders:
                outcome = await self._tenders.upsert(tender)
                if outcome == "inserted":
                    run.tenders_inserted += 1
                elif outcome == "updated":
                    run.tenders_updated += 1
                else:
                    run.tenders_unchanged += 1

            run.tenders_expired_marked = await self._tenders.mark_expired()
            run.status = ScrapeRunStatus.COMPLETED
            run.finished_at = datetime.now(UTC)
            await self._runs.update(run)

            logger.info(
                "[%s] Scrape completed: pages=%d found=%d inserted=%d updated=%d unchanged=%d expired=%d",
                source.value,
                run.pages_fetched,
                run.tenders_found,
                run.tenders_inserted,
                run.tenders_updated,
                run.tenders_unchanged,
                run.tenders_expired_marked,
            )
            return run

        except ScraperBlockedError as exc:
            run.status = (
                ScrapeRunStatus.BLOCKED_MAINTENANCE
                if exc.block_kind == "maintenance"
                else ScrapeRunStatus.BLOCKED_CAPTCHA
            )
            run.block_reason = f"{exc.block_kind}: {exc.message}"
            run.finished_at = datetime.now(UTC)
            await self._runs.update(run)
            logger.warning(
                "[%s] Scrape stopped safely (%s): %s", source.value, exc.block_kind, exc.message
            )
            return run

        except Exception as exc:
            run.status = ScrapeRunStatus.FAILED
            run.error_message = f"{type(exc).__name__}: {exc}"
            run.finished_at = datetime.now(UTC)
            await self._runs.update(run)
            logger.exception("[%s] Scrape failed", source.value)
            return run

    async def run_all_enabled(
        self,
        *,
        max_pages: int | None = None,
        fetch_details: bool | None = None,
    ) -> list[ScrapeRun]:
        """Run all enabled portal scrapers concurrently (each portal keeps its own polite session)."""
        sources = self._registry.list_enabled_sources()
        tasks = [
            self.run_source(src, max_pages=max_pages, fetch_details=fetch_details)
            for src in sources
        ]
        return list(await asyncio.gather(*tasks))
