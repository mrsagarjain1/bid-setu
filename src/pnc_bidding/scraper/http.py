"""Async HTTP client built on `primp` with full TLS verification, politeness, and block detection."""

from __future__ import annotations

import asyncio
import hashlib
import logging
import os
import re
import ssl
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path

import certifi
import primp
from tenacity import retry, retry_if_exception_type, stop_after_attempt, wait_exponential

from pnc_bidding.core.config import Settings
from pnc_bidding.core.exceptions import ScraperBlockedError

logger = logging.getLogger(__name__)

_CA_BUNDLE_LOCK_PATH: str | None = None

_MAINTENANCE_PATTERNS = [
    re.compile(r"<title>\s*Portal\s+Maintenance\s*</title>", re.IGNORECASE),
    re.compile(r"Portal\s+Under\s+Maintenance", re.IGNORECASE),
    re.compile(r"SERVICE\s+TEMPORARILY\s+UNAVAILABLE", re.IGNORECASE),
]

_CAPTCHA_PATTERNS = [
    re.compile(r"Performing\s+security\s+verification", re.IGNORECASE),
    re.compile(r"<title>\s*Just\s+a\s+moment\.\.\.\s*</title>", re.IGNORECASE),
    re.compile(r"__cf_chl_", re.IGNORECASE),
    re.compile(r"challenges\.cloudflare\.com/turnstile", re.IGNORECASE),
    re.compile(r"id=[\"']captchaText[\"']|captchaImage|Enter\s+Captcha", re.IGNORECASE),
]


@dataclass(frozen=True)
class FetchedPage:
    url: str
    status_code: int
    html: str
    content_sha256: str


def detect_portal_block(url: str, status_code: int, html: str) -> tuple[str, str] | None:
    """Detect maintenance pages or CAPTCHA/bot-verification gates without bypassing them.

    Returns (block_kind, reason) or None when the response looks like normal content.
    """
    if "/Announcement.html" in url or any(p.search(html) for p in _MAINTENANCE_PATTERNS):
        return ("maintenance", "Portal returned a maintenance / temporarily unavailable page.")

    if status_code == 403:
        if any(p.search(html) for p in _CAPTCHA_PATTERNS):
            return ("captcha", "Portal returned HTTP 403 with a bot-verification / CAPTCHA gate.")
        return ("captcha", "Portal returned HTTP 403 Forbidden (access blocked).")

    if any(p.search(html) for p in _CAPTCHA_PATTERNS):
        return ("captcha", "Portal page requires CAPTCHA or bot verification.")

    return None


def resolve_ca_bundle(explicit_path: str | None = None) -> str:
    """Build or return a PEM CA bundle combining certifi with Windows OS trust stores.

    Many Indian government portals use CAs or omit intermediates that Windows trusts via its
    system certificate store (`ROOT` + `CA`). Exporting them once lets `primp` keep strict
    TLS verification (`verify=True`) enabled without disabling certificate checks.
    """
    global _CA_BUNDLE_LOCK_PATH
    if explicit_path and explicit_path.strip():
        return explicit_path.strip()
    if _CA_BUNDLE_LOCK_PATH and Path(_CA_BUNDLE_LOCK_PATH).exists():
        return _CA_BUNDLE_LOCK_PATH

    pems: list[str] = [Path(certifi.where()).read_text(encoding="utf-8")]
    if os.name == "nt" and hasattr(ssl, "enum_certificates"):
        for store_name in ("ROOT", "CA"):
            try:
                for cert_bytes, encoding, _trust in ssl.enum_certificates(store_name):
                    if encoding == "x509_asn":
                        pems.append(ssl.DER_cert_to_PEM_cert(cert_bytes))
            except OSError as exc:
                logger.warning("Could not read Windows %s certificate store: %s", store_name, exc)

    bundle_path = Path(tempfile.gettempdir()) / "pnc_bidding_ca_bundle.pem"
    bundle_path.write_text("\n".join(pems), encoding="ascii")
    _CA_BUNDLE_LOCK_PATH = str(bundle_path)
    return _CA_BUNDLE_LOCK_PATH


class _TransientHttpError(Exception):
    """Internal marker for transient 5xx or transport errors eligible for retry."""


class PoliteHttpClient:
    """Async primp client with per-session rate limiting, retries, and block detection."""

    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        self._delay = settings.scraper_request_delay_seconds
        self._last_request_at: float = 0.0
        self._client: primp.AsyncClient | None = None

    async def __aenter__(self) -> PoliteHttpClient:
        ca_bundle = resolve_ca_bundle(self._settings.scraper_ca_cert_file)
        self._client = primp.AsyncClient(
            impersonate=self._settings.scraper_impersonate,
            headers={
                "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
                "Accept-Language": "en-IN,en-US;q=0.9,en;q=0.8",
            },
            cookie_store=True,
            follow_redirects=True,
            timeout=self._settings.scraper_timeout_seconds,
            verify=True,
            ca_cert_file=ca_bundle,
        )
        await self._client.__aenter__()
        return self

    async def __aexit__(self, exc_type, exc, tb) -> None:
        if self._client is not None:
            await self._client.__aexit__(exc_type, exc, tb)
            self._client = None

    async def _sleep_politely(self) -> None:
        if self._last_request_at > 0:
            elapsed = time.monotonic() - self._last_request_at
            remaining = self._delay - elapsed
            if remaining > 0:
                await asyncio.sleep(remaining)

    @retry(
        retry=retry_if_exception_type(_TransientHttpError),
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=1.0, min=1.0, max=8.0),
        reraise=True,
    )
    async def get_html(self, url: str) -> FetchedPage:
        """Fetch an HTML page politely, raising ScraperBlockedError on CAPTCHA/maintenance."""
        if self._client is None:
            raise RuntimeError("PoliteHttpClient must be used inside an async context manager.")

        await self._sleep_politely()
        self._last_request_at = time.monotonic()

        try:
            resp = await self._client.get(url)
        except (primp.TimeoutError, primp.ConnectError, primp.DNSError, primp.RequestError) as exc:
            logger.warning("Transient transport error fetching %s: %s", url, exc)
            raise _TransientHttpError(str(exc)) from exc

        status_code = int(resp.status_code)
        final_url = str(resp.url)
        html = resp.text

        block = detect_portal_block(final_url, status_code, html)
        if block is not None:
            block_kind, reason = block
            raise ScraperBlockedError(reason, block_kind=block_kind, url=final_url)

        if status_code >= 500 or status_code == 429:
            logger.warning("Retryable HTTP %d for %s", status_code, final_url)
            raise _TransientHttpError(f"HTTP {status_code} from {final_url}")

        if status_code >= 400:
            raise primp.StatusError(f"HTTP {status_code} for {final_url}")

        digest = hashlib.sha256(html.encode("utf-8")).hexdigest()
        return FetchedPage(
            url=final_url,
            status_code=status_code,
            html=html,
            content_sha256=digest,
        )
