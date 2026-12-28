"""UTC clock helpers.

MEMBERHUB_NOW fixes the clock (ISO-8601, UTC) for deterministic tests.
All timestamps are stored and exposed with second precision as YYYY-MM-DDTHH:MM:SSZ.
"""
from __future__ import annotations

import os
from datetime import date, datetime, timezone

ISO_FORMAT = "%Y-%m-%dT%H:%M:%SZ"


def now() -> datetime:
    raw = os.environ.get("MEMBERHUB_NOW")
    if raw:
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc).replace(microsecond=0)
    return datetime.now(timezone.utc).replace(microsecond=0)


def iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime(ISO_FORMAT)


def today() -> date:
    return now().date()


def parse_iso_date(value: str) -> date:
    return date.fromisoformat(value)


def parse_iso_dt(value: str) -> datetime:
    dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)
