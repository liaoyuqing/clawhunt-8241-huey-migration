"""Pure business rules shared by v1 (SQLite) and v2 (PostgreSQL).

Money is always integer cents. Percentage discounts are evaluated with
decimal.Decimal and ROUND_HALF_UP so both backends produce identical cents.
"""
from __future__ import annotations

from datetime import date
from decimal import Decimal, ROUND_HALF_UP

TIER_RATES = {"silver": 110, "gold": 95, "platinum": 80}
TIER_DISCOUNTS = {
    "silver": Decimal("0"),
    "gold": Decimal("0.05"),
    "platinum": Decimal("0.125"),
}
VALID_TIERS = ("silver", "gold", "platinum")
MEMBER_STATUSES = ("active", "suspended", "closed")
LEASE_STATUSES = ("active", "ended", "cancelled")
INVOICE_STATUSES = ("open", "paid", "void")
TIER_TRANSITIONS = {
    "silver": ("silver", "gold", "platinum"),
    "gold": ("gold", "platinum"),
    "platinum": ("platinum",),
}
MEMBER_STATUS_TRANSITIONS = {
    "active": ("active", "suspended", "closed"),
    "suspended": ("suspended", "active", "closed"),
    "closed": ("closed",),
}
MAX_SEAT_LIMIT = 500
MAX_UNITS = 100
MAX_LEASE_DAYS = 730
DUE_DAY_OFFSET_MONTHS = 1


def tier_transition_allowed(old: str, new: str) -> bool:
    return old in TIER_TRANSITIONS and new in TIER_TRANSITIONS[old]


def status_transition_allowed(old: str, new: str) -> bool:
    return old in MEMBER_STATUS_TRANSITIONS and new in MEMBER_STATUS_TRANSITIONS[old]


def inclusive_days(start: date, end: date) -> int:
    return (end - start).days + 1


def amount_breakdown(rate_cents: int, unit_count: int, days: int, tier: str) -> dict:
    subtotal = Decimal(rate_cents) * Decimal(unit_count) * Decimal(days)
    discount = (subtotal * TIER_DISCOUNTS[tier]).quantize(
        Decimal("1"), rounding=ROUND_HALF_UP
    )
    amount = subtotal - discount
    return {
        "days": days,
        "subtotal_cents": int(subtotal),
        "discount_cents": int(discount),
        "amount_cents": int(amount),
    }


def next_billing_date(issued: date, billing_day: int) -> date:
    """Due date = the lease billing day in the month after issue."""
    year = issued.year + 1 if issued.month == 12 else issued.year
    month = 1 if issued.month == 12 else issued.month + 1
    return date(year, month, billing_day)
