"""Shapes the model returns for fact extraction, and parsing helpers for its loose values.

These models are deliberately forgiving (strings for numbers, null for empty lists). Nothing in
them is trusted: `facts.py` checks every source against the stored page text before use.
"""

from __future__ import annotations

import re
from datetime import UTC, datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, field_validator

from bid_setu.domain.models import IST


def parse_moment(value: str | None) -> tuple[datetime | None, bool]:
    """Parse an ISO date or date-time from the model. Naive values are read as IST.

    Returns (moment, has_time). A date without a time gets 00:00 and has_time False.
    """
    if not value or not isinstance(value, str):
        return None, False
    text = value.strip()
    if not text or text.lower() in {"null", "none", "n/a"}:
        return None, False
    has_time = bool(re.search(r"[T ]\d{1,2}:\d{2}", text))
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None, False
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=IST)
    return parsed.astimezone(UTC), has_time


def _to_int(value: Any) -> Any:
    if value is None or isinstance(value, bool):
        return value
    if isinstance(value, str):
        cleaned = value.replace(",", "").strip()
        try:
            return round(float(cleaned))
        except ValueError:
            return value
    if isinstance(value, float):
        return round(value)
    return value


def _to_page(value: Any) -> Any:
    if isinstance(value, str):
        match = re.search(r"\d+", value)
        return int(match.group(0)) if match else None
    if isinstance(value, float):
        return round(value)
    return value


class _Loose(BaseModel):
    model_config = ConfigDict(extra="ignore")


class RawSource(_Loose):
    doc: str = ""
    page: int | None = None
    quote: str = ""

    @field_validator("page", mode="before")
    @classmethod
    def _page(cls, value: Any) -> Any:
        return _to_page(value)

    @field_validator("doc", "quote", mode="before")
    @classmethod
    def _text(cls, value: Any) -> Any:
        return "" if value is None else str(value)


class RawText(_Loose):
    value: str
    source: RawSource


class RawAmount(_Loose):
    value_inr: int
    source: RawSource

    @field_validator("value_inr", mode="before")
    @classmethod
    def _amount(cls, value: Any) -> Any:
        return _to_int(value)


class RawNumber(_Loose):
    value: float
    source: RawSource


class RawDate(_Loose):
    event: str = "other"
    label: str = ""
    at: str | None = None
    note: str | None = None
    source: RawSource | None = None


class RawEligibility(_Loose):
    kind: str = "other"
    title: str = ""
    text: str
    amount_inr: int | None = None
    source: RawSource

    @field_validator("amount_inr", mode="before")
    @classmethod
    def _amount(cls, value: Any) -> Any:
        return _to_int(value)


class RawTerm(_Loose):
    kind: str = "other"
    text: str
    source: RawSource


class RawForm(_Loose):
    name: str
    source: RawSource | None = None


class RawNotable(_Loose):
    text: str
    why: str = ""
    source: RawSource


class RawCore(_Loose):
    """What the model returns for the NIT and RFP of one tender."""

    short_name: RawText | None = None
    work: RawText | None = None
    mode: RawText | None = None
    estimated_cost: RawAmount | None = None
    bid_security: RawAmount | None = None
    document_fee: RawAmount | None = None
    completion_months: RawNumber | None = None
    maintenance_months: RawNumber | None = None
    bid_validity_days: RawNumber | None = None
    submission: RawText | None = None
    key_dates: list[RawDate] = []
    eligibility: list[RawEligibility] = []
    terms: list[RawTerm] = []
    forms: list[RawForm] = []
    notable: list[RawNotable] = []

    @field_validator("key_dates", "eligibility", "terms", "forms", "notable", mode="before")
    @classmethod
    def _none_to_list(cls, value: Any) -> Any:
        return [] if value is None else value


class RawChange(_Loose):
    field: str = "other"
    label: str = ""
    old_at: str | None = None
    new_at: str | None = None
    summary: str = ""
    source: RawSource
    old_source: RawSource | None = None
    """The line that states old_at. A table keeps the old and the new value in different blocks, so
    the quote of new_at (`source`) often cannot hold both."""


class RawNote(_Loose):
    summary: str
    source: RawSource


class RawCorrigendum(_Loose):
    doc: str = ""
    number: int | None = None
    issued_on: str | None = None
    unreadable: bool = False
    changes: list[RawChange] = []
    other_changes: list[RawNote] = []

    @field_validator("number", mode="before")
    @classmethod
    def _number(cls, value: Any) -> Any:
        return _to_page(value)

    @field_validator("changes", "other_changes", mode="before")
    @classmethod
    def _none_to_list(cls, value: Any) -> Any:
        return [] if value is None else value


class RawCorrigenda(_Loose):
    corrigenda: list[RawCorrigendum] = []

    @field_validator("corrigenda", mode="before")
    @classmethod
    def _none_to_list(cls, value: Any) -> Any:
        return [] if value is None else value
