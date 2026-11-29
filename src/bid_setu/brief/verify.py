"""Checks that a quoted fact really is on the cited page (quote text, amounts, numbers, dates).

The model reads long documents and can misread or invent. Nothing it returns is trusted until the
quote is found in the stored text of the cited page and the number or date in the fact is found in
the quote.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from difflib import SequenceMatcher

from bid_setu.domain.brief import FactSource
from bid_setu.domain.models import IST, DocumentKind

_NON_ALNUM = re.compile(r"[^0-9a-z]+")
_NUMBER = re.compile(r"\d[\d,]*(?:\.\d+)?")
_MULTIPLIERS = (1, 1_000, 100_000, 10_000_000)

_MONTHS = {
    "jan": 1,
    "january": 1,
    "feb": 2,
    "february": 2,
    "mar": 3,
    "march": 3,
    "apr": 4,
    "april": 4,
    "may": 5,
    "jun": 6,
    "june": 6,
    "jul": 7,
    "july": 7,
    "aug": 8,
    "august": 8,
    "sep": 9,
    "sept": 9,
    "september": 9,
    "oct": 10,
    "october": 10,
    "nov": 11,
    "november": 11,
    "dec": 12,
    "december": 12,
}
_DATE_NUMERIC = re.compile(r"\b(\d{1,2})\s*[./\-]\s*(\d{1,2})\s*[./\-]\s*(\d{4})\b")
_DATE_DAY_MONTH = re.compile(
    r"\b(\d{1,2})(?:st|nd|rd|th)?[\s\-]+([A-Za-z]{3,9})\.?[\s,\-]+(\d{4})\b"
)
_DATE_MONTH_DAY = re.compile(r"\b([A-Za-z]{3,9})\.?\s+(\d{1,2})(?:st|nd|rd|th)?,?\s+(\d{4})\b")
_DATE_ISO = re.compile(r"\b(\d{4})-(\d{2})-(\d{2})\b")
_TIME_COLON = re.compile(
    r"(?<![\d.:])(\d{1,2}):(\d{2})(?!\d)\s*(a\.?m\.?|p\.?m\.?)?", re.IGNORECASE
)
_TIME_DOT = re.compile(
    r"(?<![\d.:])(\d{1,2})\.(\d{2})(?!\d)\s*(?:hrs?|hours|a\.?m\.?|p\.?m\.?|ist)\b", re.IGNORECASE
)
_TIME_COMPACT = re.compile(r"(?<!\d)(\d{2})(\d{2})\s*(?:hrs?|hours)\b", re.IGNORECASE)
_TIME_AMPM = re.compile(r"(?<![\d:.])(\d{1,2})\s*(a\.?m\.?|p\.?m\.?)(?![a-z])", re.IGNORECASE)


def normalize_text(text: str) -> str:
    """Lower-case letters and digits only, single spaces: makes quotes comparable across PDFs."""
    folded = unicodedata.normalize("NFKC", text).casefold()
    return _NON_ALNUM.sub(" ", folded).strip()


def tokenize(text: str) -> list[str]:
    return normalize_text(text).split()


@dataclass(frozen=True)
class QuoteMatch:
    found: bool
    page: int | None = None
    coverage: float = 0.0
    exact: bool = False


def _fuzzy_coverage(quote_tokens: list[str], page_tokens: list[str]) -> float:
    """Share of quote tokens found in order near one spot of the page (tolerates OCR noise)."""
    size = len(quote_tokens)
    if size < 6 or not page_tokens:
        return 0.0
    anchors = {quote_tokens[0], quote_tokens[1], quote_tokens[size // 2], quote_tokens[-1]}
    best = 0.0
    seen_windows: set[int] = set()
    for index, token in enumerate(page_tokens):
        if token not in anchors:
            continue
        window_key = index // max(1, size // 2)
        if window_key in seen_windows:
            continue
        seen_windows.add(window_key)
        start = max(0, index - size)
        end = min(len(page_tokens), index + size + 3)
        matcher = SequenceMatcher(None, quote_tokens, page_tokens[start:end], autojunk=False)
        blocks = matcher.get_matching_blocks()
        coverage = sum(b.size for b in blocks) / size
        longest = max((b.size for b in blocks), default=0)
        if coverage >= 0.9 and longest >= 0.5 * size:
            best = max(best, coverage)
        if best >= 0.999:
            break
    return best


def find_quote(
    quote: str,
    pages: Mapping[int, str],
    *,
    preferred_page: int | None = None,
    cache: dict[int, list[str]] | None = None,
) -> QuoteMatch:
    """Find the quote on the preferred page, the pages next to it, then anywhere in the document."""
    quote_tokens = tokenize(quote)
    if len(quote_tokens) < 2 or not pages:
        return QuoteMatch(found=False)

    tokens_of = cache if cache is not None else {}

    def page_tokens(page_no: int) -> list[str]:
        if page_no not in tokens_of:
            tokens_of[page_no] = tokenize(pages[page_no])
        return tokens_of[page_no]

    ordered: list[int] = []
    if preferred_page is not None and preferred_page in pages:
        ordered.append(preferred_page)
    if preferred_page is not None:
        ordered.extend(p for p in (preferred_page - 1, preferred_page + 1) if p in pages)
    ordered.extend(p for p in sorted(pages) if p not in ordered)

    needle = " " + " ".join(quote_tokens) + " "
    for page_no in ordered:
        if needle in " " + " ".join(page_tokens(page_no)) + " ":
            return QuoteMatch(found=True, page=page_no, coverage=1.0, exact=True)

    # A quote can run over a page break, so also look at each page joined with the next one.
    for page_no in ordered:
        if page_no + 1 in pages:
            joined = page_tokens(page_no) + page_tokens(page_no + 1)
            if needle in " " + " ".join(joined) + " ":
                return QuoteMatch(found=True, page=page_no, coverage=1.0, exact=True)

    best = QuoteMatch(found=False)
    for page_no in ordered[:3]:
        coverage = _fuzzy_coverage(quote_tokens, page_tokens(page_no))
        if coverage > best.coverage:
            best = QuoteMatch(found=coverage >= 0.9, page=page_no, coverage=coverage, exact=False)
    return best


def numbers_in(text: str) -> list[Decimal]:
    """All numbers in a text, reading '35,67,51,000' and '3567.51' alike."""
    found: list[Decimal] = []
    for match in _NUMBER.finditer(text):
        raw = match.group(0).rstrip(",").replace(",", "")
        try:
            found.append(Decimal(raw))
        except InvalidOperation:
            continue
    return found


def amount_in_quote(value_inr: int, quote: str) -> bool:
    """True when the amount appears in the quote as rupees, thousands, lakh or crore."""
    target = Decimal(value_inr)
    return any(
        number * multiplier == target for number in numbers_in(quote) for multiplier in _MULTIPLIERS
    )


def number_in_quote(value: float, quote: str) -> bool:
    target = Decimal(str(value))
    return any(number == target for number in numbers_in(quote))


def _add_date(target: set[date], year: int, month: int, day: int) -> None:
    try:
        target.add(date(year, month, day))
    except ValueError:
        return


def dates_in(text: str) -> set[date]:
    """Calendar dates written as 05.10.2026, 5-Oct-2026, 10th December 2026 or 2026-10-05."""
    found: set[date] = set()
    for match in _DATE_NUMERIC.finditer(text):
        day, month, year = (int(g) for g in match.groups())
        _add_date(found, year, month, day)
    for match in _DATE_DAY_MONTH.finditer(text):
        month = _MONTHS.get(match.group(2).lower())
        if month:
            _add_date(found, int(match.group(3)), month, int(match.group(1)))
    for match in _DATE_MONTH_DAY.finditer(text):
        month = _MONTHS.get(match.group(1).lower())
        if month:
            _add_date(found, int(match.group(3)), month, int(match.group(2)))
    for match in _DATE_ISO.finditer(text):
        year, month, day = (int(g) for g in match.groups())
        _add_date(found, year, month, day)
    return found


def without_dates(text: str) -> str:
    for pattern in (_DATE_NUMERIC, _DATE_DAY_MONTH, _DATE_MONTH_DAY, _DATE_ISO):
        text = pattern.sub(" ", text)
    return text


def _to_24h(hour: int, meridiem: str | None) -> int:
    if not meridiem:
        return hour
    is_pm = meridiem.lower().startswith("p")
    if is_pm and hour < 12:
        return hour + 12
    if not is_pm and hour == 12:
        return 0
    return hour


def without_times(text: str) -> str:
    """The text with dates and clock times blanked out, to look at the plain numbers left."""
    cleaned = without_dates(text)
    for pattern in (_TIME_COLON, _TIME_DOT, _TIME_COMPACT, _TIME_AMPM):
        cleaned = pattern.sub(" ", cleaned)
    return cleaned


def times_in(text: str) -> set[tuple[int, int]]:
    """Clock times such as '11:00', '11.00 hrs', '1100 Hrs' or '3 PM' as (hour, minute), 24-hour."""
    cleaned = without_dates(text)
    found: set[tuple[int, int]] = set()
    for match in _TIME_COLON.finditer(cleaned):
        hour = _to_24h(int(match.group(1)), match.group(3))
        minute = int(match.group(2))
        if 0 <= hour < 24 and 0 <= minute < 60:
            found.add((hour, minute))
    for match in _TIME_DOT.finditer(cleaned):
        hour, minute = int(match.group(1)), int(match.group(2))
        if 0 <= hour < 24 and 0 <= minute < 60:
            found.add((hour, minute))
    for match in _TIME_COMPACT.finditer(cleaned):
        hour, minute = int(match.group(1)), int(match.group(2))
        if 0 <= hour < 24 and 0 <= minute < 60:
            found.add((hour, minute))
    for match in _TIME_AMPM.finditer(cleaned):
        hour = _to_24h(int(match.group(1)), match.group(2))
        if 0 <= hour < 24:
            found.add((hour, 0))
    return found


@dataclass(frozen=True)
class DocumentText:
    """The stored text of one document, used to check quotes against its pages."""

    token: str
    doc_id: str
    kind: DocumentKind
    label: str
    url: str
    pages: Mapping[int, str]
    ocr_pages: frozenset[int] = field(default_factory=frozenset)


class SourceVerifier:
    """Turns the document, page and quote returned by the model into a checked FactSource."""

    def __init__(self, documents: Sequence[DocumentText]) -> None:
        self._by_token = {d.token.upper(): d for d in documents}
        self._token_cache: dict[str, dict[int, list[str]]] = {
            d.token.upper(): {} for d in documents
        }

    def document(self, doc_token: str) -> DocumentText | None:
        return self._by_token.get(str(doc_token).strip().upper())

    def check(
        self,
        doc_token: str,
        page: int | None,
        quote: str,
        *,
        amount_inr: int | None = None,
        number: float | None = None,
        dates: Sequence[tuple[datetime, bool]] = (),
    ) -> FactSource:
        """Verify one source. `dates` holds (moment, has_time) pairs that the quote must contain."""
        key = str(doc_token).strip().upper()
        document = self._by_token.get(key)
        clean_quote = " ".join((quote or "").split())
        if document is None:
            return FactSource(
                page=page, quote=clean_quote, verified=False, verification="unknown_document"
            )
        base = {
            "doc_id": document.doc_id,
            "doc_kind": document.kind,
            "doc_label": document.label,
            "url": document.url,
        }
        if not clean_quote:
            return FactSource(**base, page=page, verified=False, verification="empty_quote")

        match = find_quote(
            clean_quote,
            document.pages,
            preferred_page=page,
            cache=self._token_cache[key],
        )
        if not match.found or match.page is None:
            return FactSource(**base, page=page, quote=clean_quote, verification="quote_not_found")

        if match.exact and match.page == page:
            status = "ok"
        elif match.exact:
            status = "ok_page_corrected"
        else:
            status = "ok_fuzzy"
        source = FactSource(
            **base,
            page=match.page,
            quote=clean_quote,
            verified=True,
            verification=status,
            from_ocr=match.page in document.ocr_pages,
        )

        failure = self._content_failure(
            clean_quote, amount_inr=amount_inr, number=number, dates=dates
        )
        if failure is not None:
            return source.model_copy(update={"verified": False, "verification": failure})
        return source

    @staticmethod
    def _content_failure(
        quote: str,
        *,
        amount_inr: int | None,
        number: float | None,
        dates: Sequence[tuple[datetime, bool]],
    ) -> str | None:
        if amount_inr is not None and not amount_in_quote(amount_inr, quote):
            return "amount_not_in_quote"
        if number is not None and not number_in_quote(number, quote):
            return "number_not_in_quote"
        if dates:
            quote_dates = dates_in(quote)
            quote_times = times_in(quote)
            for moment, has_time in dates:
                local = moment.astimezone(IST) if moment.tzinfo else moment
                if local.date() not in quote_dates:
                    return "date_not_in_quote"
                if has_time and quote_times and (local.hour, local.minute) not in quote_times:
                    return "time_not_in_quote"
        return None
