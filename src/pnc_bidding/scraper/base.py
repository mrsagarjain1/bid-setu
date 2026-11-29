"""Base scraper contract and source descriptor metadata."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field

from pnc_bidding.domain.models import RawPage, SourceId, Tender
from pnc_bidding.scraper.http import PoliteHttpClient


@dataclass(frozen=True)
class SourceDescriptor:
    source: SourceId
    name: str
    base_url: str
    portal_type: str
    enabled: bool
    notes: str


@dataclass
class ScrapeOutput:
    tenders: list[Tender] = field(default_factory=list)
    raw_pages: list[RawPage] = field(default_factory=list)
    pages_fetched: int = 0


class BaseScraper(ABC):
    """Contract implemented by every government portal adapter."""

    descriptor: SourceDescriptor

    @abstractmethod
    async def scrape(
        self,
        http: PoliteHttpClient,
        *,
        run_id: str,
        max_pages: int,
        fetch_details: bool = True,
    ) -> ScrapeOutput:
        """Fetch and parse active/current tenders from the portal."""
