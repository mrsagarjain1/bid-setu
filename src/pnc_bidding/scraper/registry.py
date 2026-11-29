"""Central registry of portal scrapers."""

from __future__ import annotations

from pnc_bidding.core.exceptions import NotFoundError
from pnc_bidding.domain.models import SourceId
from pnc_bidding.scraper.base import BaseScraper, SourceDescriptor
from pnc_bidding.scraper.sources.gepnic.base import (
    create_morth_scraper,
    create_nhai_scraper,
    create_pmgsy_scraper,
)
from pnc_bidding.scraper.sources.nhidcl.scraper import NhidclScraper


class ScraperRegistry:
    """Maps SourceId values to their configured portal scraper implementations."""

    def __init__(self, scrapers: list[BaseScraper] | None = None) -> None:
        items = scrapers or [
            NhidclScraper(),
            create_pmgsy_scraper(),
            create_nhai_scraper(),
            create_morth_scraper(),
        ]
        self._scrapers: dict[SourceId, BaseScraper] = {s.descriptor.source: s for s in items}

    def get(self, source: SourceId) -> BaseScraper:
        scraper = self._scrapers.get(source)
        if scraper is None:
            raise NotFoundError(f"Unknown tender source: {source}")
        return scraper

    def list_descriptors(self) -> list[SourceDescriptor]:
        return [s.descriptor for s in self._scrapers.values()]

    def list_enabled_sources(self) -> list[SourceId]:
        return [s.descriptor.source for s in self._scrapers.values() if s.descriptor.enabled]
