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

from bid_setu.core.config import Settings
from bid_setu.core.exceptions import DocumentDownloadError, ScraperBlockedError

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


@dataclass(frozen=True)
class FetchedFile:
    """A file saved to disk by `PoliteHttpClient.download_file`."""

    url: str
    path: Path
    size_bytes: int
    content_sha256: str
    content_type: str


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

    bundle_path = Path(tempfile.gettempdir()) / "bid_setu_ca_bundle.pem"
    bundle_path.write_text("\n".join(pems), encoding="ascii")
    _CA_BUNDLE_LOCK_PATH = str(bundle_path)
    return _CA_BUNDLE_LOCK_PATH


class _TransientHttpError(Exception):
    """Internal marker for transient 5xx or transport errors eligible for retry."""


_PDF_MARKER = b"%PDF-"
_WRITE_BUFFER_BYTES = 1024 * 1024
_BLOCK_SNIFF_BYTES = 200_000


class PoliteHttpClient:
    """Async primp client with per-session rate limiting, retries, and block detection."""

    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        self._delay = settings.scraper_request_delay_seconds
        self._last_request_at: float = 0.0
        # Several tasks may share one client (parallel PDF downloads); the lock keeps the start of
        # their requests at least `delay` seconds apart.
        self._turn_lock = asyncio.Lock()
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
        """Wait for this task's turn, then record the time the request starts."""
        async with self._turn_lock:
            if self._last_request_at > 0:
                remaining = self._delay - (time.monotonic() - self._last_request_at)
                if remaining > 0:
                    await asyncio.sleep(remaining)
            self._last_request_at = time.monotonic()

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

    async def download_file(
        self,
        url: str,
        dest: Path,
        *,
        timeout_seconds: float,
        max_bytes: int,
    ) -> FetchedFile:
        """Download a PDF to `dest` politely, with a size cap, retries and portal-block detection.

        The bytes are streamed into `<dest>.part` and moved into place only when the whole file has
        arrived and starts with the PDF marker, so a half-finished download never looks complete.
        """
        try:
            return await self._download_once(
                url, dest, timeout_seconds=timeout_seconds, max_bytes=max_bytes
            )
        except _TransientHttpError as exc:
            raise DocumentDownloadError(f"Download failed after retries: {exc}") from exc

    @retry(
        retry=retry_if_exception_type(_TransientHttpError),
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=2.0, min=2.0, max=20.0),
        reraise=True,
    )
    async def _download_once(
        self,
        url: str,
        dest: Path,
        *,
        timeout_seconds: float,
        max_bytes: int,
    ) -> FetchedFile:
        if self._client is None:
            raise RuntimeError("PoliteHttpClient must be used inside an async context manager.")

        await self._sleep_politely()
        try:
            resp = await self._client.get(
                url,
                timeout=timeout_seconds,
                read_timeout=min(timeout_seconds, 90.0),
                stream=True,
            )
        except (primp.TimeoutError, primp.ConnectError, primp.DNSError, primp.RequestError) as exc:
            logger.warning("Transient transport error downloading %s: %s", url, exc)
            raise _TransientHttpError(str(exc)) from exc

        part = dest.with_name(dest.name + ".part")
        handle = None
        moved = False
        try:
            status_code = int(resp.status_code)
            final_url = str(resp.url)
            headers = {str(k).lower(): str(v) for k, v in resp.headers.items()}
            content_type = headers.get("content-type", "")

            if status_code >= 500 or status_code == 429:
                raise _TransientHttpError(f"HTTP {status_code} from {final_url}")
            if status_code >= 400 or "html" in content_type.lower():
                text = (await _read_prefix(resp, _BLOCK_SNIFF_BYTES)).decode("utf-8", "replace")
                block = detect_portal_block(final_url, status_code, text)
                if block is not None:
                    block_kind, reason = block
                    raise ScraperBlockedError(reason, block_kind=block_kind, url=final_url)
                if status_code >= 400:
                    raise DocumentDownloadError(f"HTTP {status_code} for {final_url}")
                raise DocumentDownloadError("The portal returned a web page instead of a PDF.")

            declared = headers.get("content-length", "")
            if declared.isdigit() and int(declared) > max_bytes:
                raise DocumentDownloadError(
                    f"File is {int(declared) / 1e6:.1f} MB, above the {max_bytes / 1e6:.1f} MB limit."
                )

            await asyncio.to_thread(dest.parent.mkdir, parents=True, exist_ok=True)
            handle = await asyncio.to_thread(part.open, "wb")
            digest = hashlib.sha256()
            total = 0
            head = bytearray()
            pdf_checked = False
            buffer = bytearray()
            try:
                async for chunk in resp.aiter_bytes():
                    total += len(chunk)
                    if total > max_bytes:
                        raise DocumentDownloadError(
                            f"File is larger than the {max_bytes / 1e6:.1f} MB limit."
                        )
                    digest.update(chunk)
                    buffer += chunk
                    if len(head) < 1024:
                        head += chunk[: 1024 - len(head)]
                    if not pdf_checked and len(head) >= 1024:
                        _require_pdf(bytes(head))
                        pdf_checked = True
                    if len(buffer) >= _WRITE_BUFFER_BYTES:
                        await asyncio.to_thread(handle.write, bytes(buffer))
                        buffer.clear()
            except primp.PrimpError as exc:
                logger.warning("Transient transport error while streaming %s: %s", url, exc)
                raise _TransientHttpError(str(exc)) from exc

            if total == 0:
                raise DocumentDownloadError("The portal returned an empty file.")
            if not pdf_checked:
                _require_pdf(bytes(head))
            if buffer:
                await asyncio.to_thread(handle.write, bytes(buffer))
            await asyncio.to_thread(handle.close)
            handle = None
            await asyncio.to_thread(os.replace, part, dest)
            moved = True
            return FetchedFile(
                url=final_url,
                path=dest,
                size_bytes=total,
                content_sha256=digest.hexdigest(),
                content_type=content_type,
            )
        finally:
            if handle is not None:
                await asyncio.to_thread(handle.close)
            if not moved:
                await asyncio.to_thread(part.unlink, missing_ok=True)
            await resp.aclose()


async def _read_prefix(resp: primp.AsyncResponse, limit: int) -> bytes:
    """Read at most `limit` bytes of a response body (to look for a CAPTCHA or error page)."""
    collected = bytearray()
    try:
        async for chunk in resp.aiter_bytes():
            collected += chunk
            if len(collected) >= limit:
                break
    except primp.PrimpError:
        pass  # whatever arrived is enough to recognise the page
    return bytes(collected[:limit])


def _require_pdf(head: bytes) -> None:
    if _PDF_MARKER not in head:
        raise DocumentDownloadError("The downloaded file is not a PDF.")
