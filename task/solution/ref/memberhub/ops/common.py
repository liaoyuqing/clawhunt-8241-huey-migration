"""Shared canonicalisation and hashing rules for sqlite v1 <-> postgres v2."""
from __future__ import annotations

import hashlib
import json
from datetime import date, datetime, timezone
from typing import Any, Iterable, Mapping

import sqlalchemy as sa

TABLE_COLUMNS: dict[str, list[str]] = {
    "members": ["id", "name", "tier", "status", "seat_limit", "created_at", "updated_at", "deleted_at"],
    "leases": ["id", "member_id", "unit_count", "start_date", "end_date", "billing_day", "daily_rate_cents", "status", "created_at", "updated_at"],
    "invoices": ["id", "invoice_no", "lease_id", "member_id", "period_start", "period_end", "days", "subtotal_cents", "discount_cents", "amount_cents", "status", "issued_at", "due_date", "paid_at", "created_at", "updated_at", "deleted_at"],
    "audit_events": ["id", "entity_type", "entity_id", "action", "actor", "payload", "created_at"],
    "outbox_events": ["id", "dedupe_key", "topic", "aggregate_type", "aggregate_id", "payload", "created_at", "published_at"],
    "counters": ["name", "value"],
}

TABLE_ORDER = ["members", "leases", "invoices", "audit_events", "outbox_events", "counters"]


def canonical_value(value: Any) -> Any:
    if isinstance(value, datetime):
        dt = value if value.tzinfo else value.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    if isinstance(value, date):
        return value.isoformat()
    return value


def canonical_row(table: str, row: Mapping[str, Any]) -> dict[str, Any]:
    return {col: canonical_value(row[col]) for col in TABLE_COLUMNS[table]}


def table_digest(table: str, rows: Iterable[Mapping[str, Any]]) -> dict[str, Any]:
    key = "name" if table == "counters" else "id"
    lines = [
        json.dumps(canonical_row(table, r), sort_keys=True, separators=(",", ":"), ensure_ascii=False)
        for r in sorted(rows, key=lambda r: r[key])
    ]
    body = "\n".join(lines) + ("\n" if lines else "")
    return {"count": len(lines), "sha256": hashlib.sha256(body.encode("utf-8")).hexdigest()}


def to_db_value(column: sa.Column, value: Any) -> Any:
    if value is None:
        return None
    if isinstance(column.type, (sa.DateTime, sa.TIMESTAMP)) and isinstance(value, str):
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    if isinstance(column.type, sa.Date) and isinstance(value, str):
        return date.fromisoformat(value)
    return value


def to_db_row(table: sa.Table, row: Mapping[str, Any]) -> dict[str, Any]:
    return {k: to_db_value(table.c[k], v) for k, v in row.items() if k in table.c}


def pg_row_to_canonical(table: str, mapping: Mapping[str, Any]) -> dict[str, Any]:
    return canonical_row(table, mapping)