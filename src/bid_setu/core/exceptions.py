"""Domain and infrastructure exception hierarchy."""

from __future__ import annotations


class AppError(Exception):
    """Base application error with stable error code and HTTP status."""

    code: str = "internal_error"
    http_status: int = 500

    def __init__(self, message: str, *, details: dict | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.details = details or {}


class NotFoundError(AppError):
    code = "not_found"
    http_status = 404


class ValidationAppError(AppError):
    code = "validation_error"
    http_status = 422


class ConflictError(AppError):
    code = "conflict"
    http_status = 409


class UnauthorizedError(AppError):
    code = "unauthorized"
    http_status = 401


class ServiceUnavailableError(AppError):
    code = "service_unavailable"
    http_status = 503


class DocumentDownloadError(AppError):
    """Raised when a tender document cannot be downloaded or is not the PDF the portal promised."""

    code = "document_download_failed"
    http_status = 502


class LlmError(AppError):
    """Raised when the language model call fails or keeps returning unusable output."""

    code = "llm_error"
    http_status = 502


class LlmNotConfiguredError(AppError):
    """Raised when an endpoint needs the language model but no Bedrock key is configured."""

    code = "llm_not_configured"
    http_status = 503


class ScraperBlockedError(AppError):
    """Raised when a portal responds with a CAPTCHA, bot-check, or maintenance page."""

    code = "scraper_blocked"
    http_status = 503

    def __init__(
        self,
        message: str,
        *,
        block_kind: str,
        url: str,
        details: dict | None = None,
    ) -> None:
        super().__init__(message, details={"block_kind": block_kind, "url": url, **(details or {})})
        self.block_kind = block_kind
        self.url = url
