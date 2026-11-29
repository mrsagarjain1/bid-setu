"""GePNIC portal adapter stubs for PMGSY, NHAI, and MoRTH.

These portals share NIC's GePNIC software and are registered in the source catalog so the
architecture is ready for them. Each adapter probes the portal politely and fails closed
with `ScraperBlockedError` whenever the portal is in maintenance or behind a CAPTCHA.
Never bypass CAPTCHAs; wire in the listing parser only for verified CAPTCHA-free views or
human-assisted sessions once the portals return from maintenance.
"""

from __future__ import annotations

import logging

from pnc_bidding.core.exceptions import ScraperBlockedError
from pnc_bidding.domain.models import SourceId
from pnc_bidding.scraper.base import BaseScraper, ScrapeOutput, SourceDescriptor
from pnc_bidding.scraper.http import PoliteHttpClient

logger = logging.getLogger(__name__)


class GePNICPortalScraper(BaseScraper):
    """Shared base for NIC GePNIC portals (PMGSY, etenders/NHAI, eprocure/MoRTH)."""

    def __init__(self, descriptor: SourceDescriptor) -> None:
        self.descriptor = descriptor

    async def scrape(
        self,
        http: PoliteHttpClient,
        *,
        run_id: str,
        max_pages: int = 20,
        fetch_details: bool = True,
    ) -> ScrapeOutput:
        # PoliteHttpClient automatically detects maintenance pages and CAPTCHA gates
        # and raises ScraperBlockedError without attempting any bypass.
        fetched = await http.get_html(self.descriptor.base_url)
        logger.info(
            "[%s] Portal reachable (%d bytes) but GePNIC HTML parser is pending post-maintenance verification.",
            self.descriptor.source.value,
            len(fetched.html),
        )
        raise ScraperBlockedError(
            (
                f"{self.descriptor.name} is reachable, but its GePNIC active-tender parser "
                "must be verified against live non-CAPTCHA views before automated extraction."
            ),
            block_kind="parser_unverified",
            url=fetched.url,
        )


def create_pmgsy_scraper() -> GePNICPortalScraper:
    return GePNICPortalScraper(
        SourceDescriptor(
            source=SourceId.PMGSY,
            name="PMGSY Rural Roads e-Procurement",
            base_url="https://pmgsytenders.gov.in/nicgep/app",
            portal_type="gepnic",
            enabled=False,
            notes="NIC GePNIC portal for SRRDA rural road tenders. Pending post-maintenance verification.",
        )
    )


def create_nhai_scraper() -> GePNICPortalScraper:
    return GePNICPortalScraper(
        SourceDescriptor(
            source=SourceId.NHAI,
            name="NHAI via Central e-Procurement (etenders.gov.in)",
            base_url="https://etenders.gov.in/eprocure/app",
            portal_type="gepnic",
            enabled=False,
            notes="NIC GePNIC portal hosting NHAI bids. Pending post-maintenance verification.",
        )
    )


def create_morth_scraper() -> GePNICPortalScraper:
    return GePNICPortalScraper(
        SourceDescriptor(
            source=SourceId.MORTH,
            name="MoRTH via Central Public Procurement Portal (eprocure.gov.in)",
            base_url="https://eprocure.gov.in/eprocure/app",
            portal_type="gepnic",
            enabled=False,
            notes="NIC GePNIC/CPPP portal hosting MoRTH bids. Pending post-maintenance verification.",
        )
    )
