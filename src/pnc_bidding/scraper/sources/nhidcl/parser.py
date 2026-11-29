"""Pure HTML parsers for NHIDCL Drupal tender listing and detail pages (no I/O)."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import UTC, datetime
from urllib.parse import urljoin, urlparse

from selectolax.lexbor import LexborHTMLParser

from pnc_bidding.domain.models import IST, DocumentKind, TenderDocument

NHIDCL_BASE_URL = "https://nhidcl.com"

_DATE_FORMATS = (
    "%d-%m-%Y %H:%M:%S",
    "%d-%m-%Y %H:%M",
    "%d-%m-%Y",
    "%d/%m/%Y %H:%M:%S",
    "%d/%m/%Y",
)

_DOC_HEADER_MAP: dict[str, DocumentKind] = {
    "nit": DocumentKind.NIT,
    "rfp": DocumentKind.RFP,
    "dca": DocumentKind.DCA,
    "schedules": DocumentKind.SCHEDULES,
    "drawings": DocumentKind.DRAWINGS,
    "boq": DocumentKind.BOQ,
}


@dataclass(frozen=True)
class NhidclListingRow:
    source_key: str
    portal_tender_id: str | None
    title: str
    state: str | None
    closing_at: datetime | None
    closing_at_raw: str | None
    detail_url: str


@dataclass(frozen=True)
class NhidclListingPage:
    rows: list[NhidclListingRow] = field(default_factory=list)
    next_page_url: str | None = None


@dataclass(frozen=True)
class NhidclDetailData:
    external_node_id: str | None = None
    title: str | None = None
    state: str | None = None
    portal_tender_id: str | None = None
    published_at: datetime | None = None
    pre_bid_meeting_at: datetime | None = None
    original_closing_at: datetime | None = None
    revised_closing_at: datetime | None = None
    technical_opening_at: datetime | None = None
    documents: list[TenderDocument] = field(default_factory=list)
    has_corrigendum: bool = False


def clean_whitespace(text: str | None) -> str:
    if not text:
        return ""
    return re.sub(r"\s+", " ", text).strip()


def parse_ist_datetime(raw: str | None, *, default_hour: int = 15) -> datetime | None:
    """Parse NHIDCL DD-MM-YYYY [HH:MM:SS] IST string into timezone-aware UTC datetime."""
    cleaned = clean_whitespace(raw)
    if not cleaned:
        return None
    for fmt in _DATE_FORMATS:
        try:
            dt = datetime.strptime(cleaned, fmt)
            if fmt in ("%d-%m-%Y", "%d/%m/%Y"):
                dt = dt.replace(hour=default_hour, minute=0, second=0)
            return dt.replace(tzinfo=IST).astimezone(UTC)
        except ValueError:
            continue
    return None


def extract_url_slug(url: str) -> str:
    path = urlparse(url).path.rstrip("/")
    segment = path.rsplit("/", 1)[-1] if "/" in path else path
    return segment or path


def parse_nhidcl_listing(
    html: str,
    *,
    base_url: str = NHIDCL_BASE_URL,
    page_url: str | None = None,
) -> NhidclListingPage:
    """Parse NHIDCL `/en/tender` Drupal table rows and optional next-page link."""
    tree = LexborHTMLParser(html)
    table = tree.css_first("table.custom-table")
    if table is None:
        return NhidclListingPage()

    rows: list[NhidclListingRow] = []
    for tr in table.css("tbody tr"):
        title_node = tr.css_first("td.views-field-nothing")
        state_node = tr.css_first("td.views-field-field-select-state")
        due_node = tr.css_first("td.views-field-field-bid-due-date")
        tid_node = tr.css_first("td.views-field-field-tender-no")
        link_node = tr.css_first("td.views-field-view-node a")

        title = clean_whitespace(title_node.text() if title_node else "")
        href = link_node.attributes.get("href", "").strip() if link_node else ""
        if not title or not href:
            continue

        detail_url = urljoin(base_url, href)
        state = clean_whitespace(state_node.text() if state_node else "") or None
        closing_raw = clean_whitespace(due_node.text() if due_node else "") or None
        closing_at = parse_ist_datetime(closing_raw)
        portal_tid = clean_whitespace(tid_node.text() if tid_node else "") or None

        # Always compute a non-empty deterministic key even when NHIDCL leaves Tender ID blank
        source_key = portal_tid if portal_tid else f"slug:{extract_url_slug(detail_url)}"

        rows.append(
            NhidclListingRow(
                source_key=source_key,
                portal_tender_id=portal_tid,
                title=title,
                state=state,
                closing_at=closing_at,
                closing_at_raw=closing_raw,
                detail_url=detail_url,
            )
        )

    next_page_url: str | None = None
    next_link = (
        tree.css_first("li.pager__item--next a")
        or tree.css_first("a[rel='next']")
        or tree.css_first("nav.pager a[title*='next' i]")
    )
    if next_link is not None:
        next_href = (next_link.attributes.get("href") or "").strip()
        if next_href:
            next_page_url = urljoin(page_url or f"{base_url}/en/tender", next_href)

    return NhidclListingPage(rows=rows, next_page_url=next_page_url)


def parse_nhidcl_detail(html: str, *, base_url: str = NHIDCL_BASE_URL) -> NhidclDetailData:
    """Parse NHIDCL tender detail page blocks (basic info, docs, dates, corrigenda)."""
    tree = LexborHTMLParser(html)

    article = tree.css_first("article[data-history-node-id]")
    external_node_id = (
        article.attributes.get("data-history-node-id") if article is not None else None
    )

    title: str | None = None
    state: str | None = None
    portal_tid: str | None = None
    for block in tree.css("div.basic_information"):
        tr = block.css_first("tbody tr")
        if tr is None:
            continue
        title_td = tr.css_first("td.views-field-field-sub-title")
        state_td = tr.css_first("td.views-field-field-select-state")
        tid_td = tr.css_first("td.views-field-field-tender-no")
        title = clean_whitespace(title_td.text() if title_td else "") or None
        state = clean_whitespace(state_td.text() if state_td else "") or None
        portal_tid = clean_whitespace(tid_td.text() if tid_td else "") or None
        if title or portal_tid:
            break

    documents: list[TenderDocument] = []
    seen_urls: set[str] = set()
    has_corrigendum = False

    # Primary document table (NIT, RFP, DCA, Schedules, Drawings)
    for block in tree.css("div.document"):
        table = block.css_first("table")
        if table is None:
            continue
        headers = [clean_whitespace(th.text()) for th in table.css("thead th")]
        for tr in table.css("tbody tr"):
            cells = tr.css("td")
            for idx, td in enumerate(cells):
                header_label = headers[idx] if idx < len(headers) else "Document"
                kind = _DOC_HEADER_MAP.get(header_label.lower(), DocumentKind.OTHER)
                for a in td.css("a"):
                    href = (a.attributes.get("href") or "").strip()
                    if not href:
                        continue
                    abs_url = urljoin(base_url, href)
                    if abs_url in seen_urls:
                        continue
                    seen_urls.add(abs_url)
                    link_label = clean_whitespace(a.text()) or header_label
                    documents.append(TenderDocument(kind=kind, label=link_label, url=abs_url))

    # Additional documents / corrigenda table
    for block in tree.css("div.other_documents"):
        for a in block.css("a"):
            href = (a.attributes.get("href") or "").strip()
            if not href:
                continue
            abs_url = urljoin(base_url, href)
            if abs_url in seen_urls:
                continue
            seen_urls.add(abs_url)
            label = clean_whitespace(a.text()) or "Additional Document"
            is_corr = "corrigendum" in label.lower() or "corrigendum" in abs_url.lower()
            if is_corr:
                has_corrigendum = True
            documents.append(
                TenderDocument(
                    kind=DocumentKind.CORRIGENDUM if is_corr else DocumentKind.OTHER,
                    label=label,
                    url=abs_url,
                )
            )

    # Important Dates table (Title | Date | Revised Date)
    published_at: datetime | None = None
    pre_bid_meeting_at: datetime | None = None
    original_closing_at: datetime | None = None
    revised_closing_at: datetime | None = None
    technical_opening_at: datetime | None = None

    for block in tree.css("div.important_date"):
        table = block.css_first("table")
        if table is None:
            continue
        for tr in table.css("tbody tr"):
            cells = tr.css("td")
            if len(cells) < 2:
                continue
            row_title = clean_whitespace(cells[0].text()).lower()
            orig_raw = clean_whitespace(cells[1].text())
            rev_raw = clean_whitespace(cells[2].text()) if len(cells) >= 3 else ""

            if row_title == "nit":
                published_at = parse_ist_datetime(rev_raw or orig_raw, default_hour=10)
            elif "pre-bid" in row_title:
                pre_bid_meeting_at = parse_ist_datetime(rev_raw or orig_raw, default_hour=11)
            elif "bid due" in row_title:
                original_closing_at = parse_ist_datetime(orig_raw, default_hour=15)
                revised_closing_at = parse_ist_datetime(rev_raw, default_hour=15)
                if (
                    original_closing_at is not None
                    and revised_closing_at is not None
                    and revised_closing_at != original_closing_at
                ):
                    has_corrigendum = True
            elif "technical bid opening" in row_title:
                technical_opening_at = parse_ist_datetime(rev_raw or orig_raw, default_hour=15)

    return NhidclDetailData(
        external_node_id=external_node_id,
        title=title,
        state=state,
        portal_tender_id=portal_tid,
        published_at=published_at,
        pre_bid_meeting_at=pre_bid_meeting_at,
        original_closing_at=original_closing_at,
        revised_closing_at=revised_closing_at,
        technical_opening_at=technical_opening_at,
        documents=documents,
        has_corrigendum=has_corrigendum,
    )
