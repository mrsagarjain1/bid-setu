"""Formatting helpers for rupee amounts and Indian Standard Time dates used in briefs."""

from __future__ import annotations

import math
from datetime import UTC, datetime
from decimal import ROUND_HALF_UP, Decimal

from bid_setu.domain.models import IST

CRORE = 10_000_000
LAKH = 100_000


def indian_grouping(value: int) -> str:
    """Group digits the Indian way: 356751000 becomes '35,67,51,000'."""
    sign = "-" if value < 0 else ""
    digits = str(abs(int(value)))
    if len(digits) <= 3:
        return sign + digits
    head, tail = digits[:-3], digits[-3:]
    groups: list[str] = []
    while len(head) > 2:
        groups.insert(0, head[-2:])
        head = head[:-2]
    if head:
        groups.insert(0, head)
    return sign + ",".join([*groups, tail])


def format_rupees(value_inr: int | float) -> str:
    """Full rupee amount such as '₹35,67,51,000'."""
    return f"₹{indian_grouping(round(value_inr))}"


def _two_decimals(number: Decimal) -> str:
    quantized = number.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    whole = int(quantized)
    fraction = f"{quantized - whole:.2f}"[1:]
    if fraction == ".00":
        fraction = ""
    return indian_grouping(whole) + fraction


def format_crore(value_inr: int | float) -> str:
    """Amount in crore with Indian grouping, for example '₹3,567.51 crore'."""
    return f"₹{_two_decimals(Decimal(value_inr) / Decimal(CRORE))} crore"


def format_amount_short(value_inr: int | float) -> str:
    """Short amount for one-line messages: '₹3,567.51 cr', '₹88.13 lakh' or '₹4,24,800'."""
    amount = Decimal(value_inr)
    if amount >= CRORE:
        return f"₹{_two_decimals(amount / Decimal(CRORE))} cr"
    if amount >= LAKH:
        return f"₹{_two_decimals(amount / Decimal(LAKH))} lakh"
    return format_rupees(value_inr)


def as_ist(value: datetime) -> datetime:
    aware = value if value.tzinfo is not None else value.replace(tzinfo=IST)
    return aware.astimezone(IST)


def format_ist(value: datetime | None, *, has_time: bool = True) -> str:
    """'10 Dec 2026, 11:00 IST' (or '10 Dec 2026' when the document gives no time)."""
    if value is None:
        return "not stated"
    local = as_ist(value)
    text = f"{local.day} {local:%b %Y}"
    if has_time:
        text += f", {local:%H:%M} IST"
    return text


def format_ist_short(value: datetime | None, *, has_time: bool = True) -> str:
    """'10 Dec 11:00' for one-line messages."""
    if value is None:
        return "not stated"
    local = as_ist(value)
    text = f"{local.day} {local:%b}"
    if has_time:
        text += f" {local:%H:%M}"
    return text


def days_until(value: datetime | None, now: datetime | None = None) -> int | None:
    """Whole days from now to the given moment, rounded up; negative when it is in the past."""
    if value is None:
        return None
    reference = now or datetime.now(UTC)
    target = value if value.tzinfo is not None else value.replace(tzinfo=IST)
    return math.ceil((target - reference).total_seconds() / 86_400)
