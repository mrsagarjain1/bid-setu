"""NHIDCL async portal scraper using PoliteHttpClient (`primp`) and pure parsers."""

from __future__ import annotations

import logging
from datetime import UTC, datetime

from pnc_bidding.domain.classifier import build_text_for_ai, classify_tender
from pnc_bidding.domain.models import (
    IST,
    RawPage,
    SourceId,
    Tender,
    compute_content_hash,
    compute_tender_status,
    format_inr_compact,
    make_tender_id,
)
from pnc_bidding.scraper.base import BaseScraper, ScrapeOutput, SourceDescriptor
from pnc_bidding.scraper.http import PoliteHttpClient
from pnc_bidding.scraper.sources.nhidcl.parser import (
    NHIDCL_BASE_URL,
    NhidclDetailData,
    NhidclListingRow,
    parse_nhidcl_detail,
    parse_nhidcl_listing,
)

logger = logging.getLogger(__name__)

NHIDCL_LISTING_URL = f"{NHIDCL_BASE_URL}/en/tender"
NHIDCL_ORG_NAME = "National Highways & Infrastructure Development Corporation Ltd. (NHIDCL)"


def _merge_closing_date(
    list_closing: datetime | None,
    detail: NhidclDetailData | None,
) -> tuple[datetime | None, datetime | None]:
    """Return (effective_closing_at, original_closing_at) preserving exact time when available."""
    if detail is None:
        return list_closing, list_closing

    orig = detail.original_closing_at or list_closing
    rev = detail.revised_closing_at

    if rev is not None:
        if list_closing is not None:
            # If the calendar date in IST matches the listing timestamp, keep listing's exact time
            if rev.astimezone(IST).date() == list_closing.astimezone(IST).date():
                return list_closing, orig
            # If revised date is later than listing date, apply listing's hour/minute to revised date
            if rev > list_closing:
                list_ist = list_closing.astimezone(IST)
                rev_ist = rev.astimezone(IST).replace(
                    hour=list_ist.hour,
                    minute=list_ist.minute,
                    second=list_ist.second,
                )
                return rev_ist.astimezone(UTC), orig
        return rev, orig

    return list_closing or orig, orig


def build_nhidcl_tender(
    row: NhidclListingRow,
    detail: NhidclDetailData | None,
    *,
    now: datetime,
) -> Tender:
    """Merge listing row + optional detail page into a canonical Tender domain model."""
    title = (detail.title if detail and detail.title else row.title).strip()
    state = (detail.state if detail and detail.state else row.state) or None
    portal_tid = row.portal_tender_id or (detail.portal_tender_id if detail else None)

    closing_at, original_closing_at = _merge_closing_date(row.closing_at, detail)
    documents = list(detail.documents) if detail else []
    has_corrigendum = detail.has_corrigendum if detail else False

    classification = classify_tender(title, NHIDCL_ORG_NAME)
    status = compute_tender_status(closing_at, now=now)
    tender_id = make_tender_id(SourceId.NHIDCL, row.source_key)

    text_for_ai = build_text_for_ai(
        title=title,
        organization=NHIDCL_ORG_NAME,
        source=SourceId.NHIDCL.value,
        portal_tender_id=portal_tid,
        state=state,
        city=None,
        category=classification.category,
        subcategories=classification.subcategories,
        closing_at_dt=closing_at,
        published_at_dt=detail.published_at if detail else None,
        estimated_value_display=format_inr_compact(None),
        documents=documents,
    )

    hash_payload = {
        "source": SourceId.NHIDCL.value,
        "source_key": row.source_key,
        "portal_tender_id": portal_tid,
        "title": title,
        "state": state,
        "closing_at": closing_at.isoformat() if closing_at else None,
        "published_at": detail.published_at.isoformat() if detail and detail.published_at else None,
        "technical_opening_at": (
            detail.technical_opening_at.isoformat()
            if detail and detail.technical_opening_at
            else None
        ),
        "documents": [d.model_dump(mode="json") for d in documents],
        "has_corrigendum": has_corrigendum,
    }

    return Tender(
        id=tender_id,
        source=SourceId.NHIDCL,
        source_key=row.source_key,
        portal_tender_id=portal_tid,
        external_node_id=detail.external_node_id if detail else None,
        title=title,
        organization=NHIDCL_ORG_NAME,
        state=state,
        city=None,
        category=classification.category,
        subcategories=classification.subcategories,
        keywords_matched=classification.keywords_matched,
        is_road_related=classification.is_road_related,
        status=status,
        published_at=detail.published_at if detail else None,
        pre_bid_meeting_at=detail.pre_bid_meeting_at if detail else None,
        original_closing_at=original_closing_at,
        closing_at=closing_at,
        closing_at_raw=row.closing_at_raw,
        technical_opening_at=detail.technical_opening_at if detail else None,
        has_corrigendum=has_corrigendum,
        source_url=row.detail_url,
        documents=documents,
        text_for_ai=text_for_ai,
        content_hash=compute_content_hash(hash_payload),
        first_seen_at=now,
        last_seen_at=now,
        portal_updated_at=now,
    )


class NhidclScraper(BaseScraper):
    """Polite scraper for NHIDCL official Current Tenders portal (Drupal HTML, no CAPTCHA)."""

    descriptor = SourceDescriptor(
        source=SourceId.NHIDCL,
        name="NHIDCL (National Highways & Infrastructure Development Corp.)",
        base_url=NHIDCL_LISTING_URL,
        portal_type="drupal_html",
        enabled=True,
        notes="Official MoRTH PSU portal covering highways, tunnels, bridges, and road consultancy.",
    )

    async def scrape(
        self,
        http: PoliteHttpClient,
        *,
        run_id: str,
        max_pages: int = 20,
        fetch_details: bool = True,
    ) -> ScrapeOutput:
        output = ScrapeOutput()
        seen_keys: set[str] = set()
        rows: list[NhidclListingRow] = []

        current_url: str | None = NHIDCL_LISTING_URL
        visited_urls: set[str] = set()

        for page_idx in range(max_pages):
            if not current_url or current_url in visited_urls:
                break
            visited_urls.add(current_url)

            logger.info("[nhidcl] Fetching listing page %d: %s", page_idx, current_url)
            fetched = await http.get_html(current_url)
            output.pages_fetched += 1
            output.raw_pages.append(
                RawPage(
                    source=SourceId.NHIDCL,
                    url=fetched.url,
                    page_kind="listing",
                    http_status=fetched.status_code,
                    content_sha256=fetched.content_sha256,
                    html=fetched.html,
                    fetched_at=datetime.now(UTC),
                    run_id=run_id,
                )
            )

            parsed_page = parse_nhidcl_listing(fetched.html, page_url=fetched.url)
            if not parsed_page.rows:
                logger.info("[nhidcl] Page %d returned 0 rows; stopping pagination.", page_idx)
                break

            new_on_page = 0
            for row in parsed_page.rows:
                if row.source_key not in seen_keys:
                    seen_keys.add(row.source_key)
                    rows.append(row)
                    new_on_page += 1

            logger.info(
                "[nhidcl] Page %d parsed %d rows (%d new).",
                page_idx,
                len(parsed_page.rows),
                new_on_page,
            )
            if new_on_page == 0 or not parsed_page.next_page_url:
                break
            current_url = parsed_page.next_page_url

        now = datetime.now(UTC)
        for row in rows:
            detail_data: NhidclDetailData | None = None
            if fetch_details:
                try:
                    logger.info("[nhidcl] Fetching detail page: %s", row.detail_url)
                    detail_fetched = await http.get_html(row.detail_url)
                    output.pages_fetched += 1
                    output.raw_pages.append(
                        RawPage(
                            source=SourceId.NHIDCL,
                            url=detail_fetched.url,
                            page_kind="detail",
                            http_status=detail_fetched.status_code,
                            content_sha256=detail_fetched.content_sha256,
                            html=detail_fetched.html,
                            fetched_at=datetime.now(UTC),
                            run_id=run_id,
                        )
                    )
                    detail_data = parse_nhidcl_detail(detail_fetched.html)
                except Exception as exc:
                    logger.warning(
                        "[nhidcl] Detail fetch failed for %s (%s); keeping listing data.",
                        row.source_key,
                        exc,
                    )

            tender = build_nhidcl_tender(row, detail_data, now=now)
            output.tenders.append(tender)

        return output
