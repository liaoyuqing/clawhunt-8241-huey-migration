"""PostgreSQL 16 store implementing the same row-dict interface as SqliteStore."""
from __future__ import annotations

import os
from datetime import date, datetime, timezone
from typing import Any, Callable

import sqlalchemy as sa
from sqlalchemy import create_engine, select, update, text
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import sessionmaker

from .ops.common import TABLE_COLUMNS, to_db_row
from .v2_models import audit_events, counters, invoices, leases, members, outbox_events

TABLES = {
    "members": members,
    "leases": leases,
    "invoices": invoices,
    "audit_events": audit_events,
    "outbox_events": outbox_events,
    "counters": counters,
}


def _iso(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        dt = value if value.tzinfo else value.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    return str(value)


def _date(value: Any) -> str | None:
    if value is None:
        return None
    return value.isoformat() if isinstance(value, date) else str(value)


def _row(table: str, mapping: Any) -> dict:
    out: dict[str, Any] = {}
    for col in TABLE_COLUMNS[table]:
        val = mapping[col]
        if col.endswith("_at") or col == "published_at":
            out[col] = _iso(val)
        elif col in ("start_date", "end_date", "period_start", "period_end", "due_date"):
            out[col] = _date(val)
        else:
            out[col] = val
    return out


class PgTx:
    """One PostgreSQL transaction; mirrors the SqliteTx interface used by service.py."""

    def __init__(self, session, write: bool = False):
        self.s = session
        self.write = write

    def next_seq(self, name: str) -> int:
        self.s.execute(
            pg_insert(counters).values(name=name, value=0).on_conflict_do_nothing(
                index_elements=["name"]
            )
        )
        value = self.s.execute(
            update(counters)
            .where(counters.c.name == name)
            .values(value=counters.c.value + 1)
            .returning(counters.c.value)
        ).scalar_one()
        return int(value)

    def _one(self, table_name: str, stmt, lock: bool = False):
        if lock and self.write:
            stmt = stmt.with_for_update()
        row = self.s.execute(stmt).first()
        return _row(table_name, row._mapping) if row is not None else None

    def get_member(self, member_id: str) -> dict | None:
        row = self._one("members", select(members).where(members.c.id == member_id), lock=True)
        if row is None or row["deleted_at"] is not None:
            return None
        return row

    def get_lease(self, lease_id: str) -> dict | None:
        return self._one("leases", select(leases).where(leases.c.id == lease_id), lock=True)

    def get_invoice(self, invoice_id: str) -> dict | None:
        row = self._one("invoices", select(invoices).where(invoices.c.id == invoice_id), lock=True)
        if row is None or row["deleted_at"] is not None:
            return None
        return row

    def get_invoice_by_period(self, lease_id: str, period_start: str, period_end: str) -> dict | None:
        return self._one(
            "invoices",
            select(invoices).where(
                invoices.c.lease_id == lease_id,
                invoices.c.period_start == date.fromisoformat(period_start),
                invoices.c.period_end == date.fromisoformat(period_end),
                invoices.c.deleted_at.is_(None),
            ),
        )

    def active_leases_for_member(self, member_id: str) -> list[dict]:
        rows = self.s.execute(
            select(leases).where(leases.c.member_id == member_id, leases.c.status == "active")
        ).all()
        return [_row("leases", r._mapping) for r in rows]

    def invoices_for_lease(self, lease_id: str) -> list[dict]:
        rows = self.s.execute(
            select(invoices).where(invoices.c.lease_id == lease_id, invoices.c.deleted_at.is_(None))
        ).all()
        return [_row("invoices", r._mapping) for r in rows]

    def overlapping_active_leases(self, member_id: str, start_date: str, end_date: str) -> list[dict]:
        rows = self.s.execute(
            select(leases).where(
                leases.c.member_id == member_id,
                leases.c.status == "active",
                leases.c.start_date <= date.fromisoformat(end_date),
                leases.c.end_date >= date.fromisoformat(start_date),
            )
        ).all()
        return [_row("leases", r._mapping) for r in rows]

    def insert_member(self, row: dict) -> None:
        self.s.execute(sa.insert(members).values(to_db_row(members, row)))

    def insert_lease(self, row: dict) -> None:
        self.s.execute(sa.insert(leases).values(to_db_row(leases, row)))

    def insert_invoice(self, row: dict) -> None:
        self.s.execute(sa.insert(invoices).values(to_db_row(invoices, row)))

    def insert_audit(self, row: dict) -> None:
        self.s.execute(sa.insert(audit_events).values(to_db_row(audit_events, row)))

    def insert_outbox(self, row: dict) -> None:
        self.s.execute(sa.insert(outbox_events).values(to_db_row(outbox_events, row)))

    def _update(self, table, key: str, row_id: str, changes: dict) -> None:
        self.s.execute(
            update(table).where(table.c[key] == row_id).values(to_db_row(table, changes))
        )

    def update_member(self, member_id: str, changes: dict) -> None:
        self._update(members, "id", member_id, changes)

    def update_lease(self, lease_id: str, changes: dict) -> None:
        self._update(leases, "id", lease_id, changes)

    def update_invoice(self, invoice_id: str, changes: dict) -> None:
        self._update(invoices, "id", invoice_id, changes)


class PgStore:
    backend = "postgres"

    def __init__(self, url: str):
        self.url = url
        self.engine = create_engine(url, pool_pre_ping=True, future=True)
        self._Session = sessionmaker(bind=self.engine, expire_on_commit=False)

    def write(self, fn: Callable[[PgTx], Any]) -> Any:
        with self._Session() as s:
            tx = PgTx(s, write=True)
            try:
                result = fn(tx)
                s.commit()
                return result
            except Exception:
                s.rollback()
                raise

    def _read(self, fn: Callable[[PgTx], Any]) -> Any:
        with self._Session() as s:
            return fn(PgTx(s, write=False))

    def get_member(self, member_id: str) -> dict | None:
        return self._read(lambda tx: tx.get_member(member_id))

    def get_lease(self, lease_id: str) -> dict | None:
        return self._read(lambda tx: tx.get_lease(lease_id))

    def get_invoice(self, invoice_id: str) -> dict | None:
        return self._read(lambda tx: tx.get_invoice(invoice_id))

    def get_invoice_by_period(self, lease_id: str, period_start: str, period_end: str) -> dict | None:
        return self._read(lambda tx: tx.get_invoice_by_period(lease_id, period_start, period_end))

    def ping(self) -> bool:
        with self._Session() as s:
            return s.execute(text("SELECT 1")).scalar_one() == 1

    def close(self) -> None:
        self.engine.dispose()
