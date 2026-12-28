"""PostgreSQL persistence for MemberHub v2.

Row dicts handed to service.py use the v1 shape: ISO-8601 strings for dates
and timestamps, integer cents for money. This module converts to/from the
typed PostgreSQL columns. Write transactions lock rows they read (SELECT ...
FOR UPDATE) and allocate sequence values with atomic counter UPDATEs, so the
unchanged service layer is safe under real parallel requests.
"""
from __future__ import annotations

import time
from datetime import date, datetime, timezone
from typing import Any, Callable

from sqlalchemy import create_engine, select, text, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session, sessionmaker

from .clock import parse_iso_date, parse_iso_dt
from .config import normalize_pg_url
from .v2_models import AuditEvent, Counter, Invoice, Lease, Member, OutboxEvent

HEAD_REVISION = "0001_v2_schema"
TABLE_NAMES = (
    "members",
    "leases",
    "invoices",
    "audit_events",
    "outbox_events",
    "counters",
)
COUNTER_NAMES = ("member", "lease", "invoice", "audit", "outbox")

# Column order is part of the public contract (backfill digest uses it).
TABLE_COLUMNS: dict[str, list[str]] = {
    "members": [
        "id", "name", "tier", "status", "seat_limit",
        "created_at", "updated_at", "deleted_at",
    ],
    "leases": [
        "id", "member_id", "unit_count", "start_date", "end_date",
        "billing_day", "daily_rate_cents", "status", "created_at", "updated_at",
    ],
    "invoices": [
        "id", "invoice_no", "lease_id", "member_id", "period_start", "period_end",
        "days", "subtotal_cents", "discount_cents", "amount_cents", "status",
        "issued_at", "due_date", "paid_at", "created_at", "updated_at", "deleted_at",
    ],
    "audit_events": [
        "id", "entity_type", "entity_id", "action", "actor", "payload", "created_at",
    ],
    "outbox_events": [
        "id", "dedupe_key", "topic", "aggregate_type", "aggregate_id", "payload",
        "created_at", "published_at",
    ],
    "counters": ["name", "value"],
}
TIMESTAMP_COLUMNS: dict[str, frozenset[str]] = {
    "members": frozenset({"created_at", "updated_at", "deleted_at"}),
    "leases": frozenset({"created_at", "updated_at"}),
    "invoices": frozenset(
        {"issued_at", "paid_at", "created_at", "updated_at", "deleted_at"}
    ),
    "audit_events": frozenset({"created_at"}),
    "outbox_events": frozenset({"created_at", "published_at"}),
}
DATE_COLUMNS: dict[str, frozenset[str]] = {
    "leases": frozenset({"start_date", "end_date"}),
    "invoices": frozenset({"period_start", "period_end", "due_date"}),
}


def format_ts(value: Any) -> Any:
    """Format a datetime (or ISO string) as YYYY-MM-DDTHH:MM:SSZ."""
    if value is None:
        return None
    if isinstance(value, str):
        dt = parse_iso_dt(value)
    elif isinstance(value, datetime):
        dt = value
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
    else:
        return value
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def format_date(value: Any) -> Any:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.date().isoformat()
    if isinstance(value, date):
        return value.isoformat()
    return parse_iso_date(str(value)).isoformat()


def to_db_value(table: str, column: str, value: Any) -> Any:
    if value is None:
        return None
    if column in TIMESTAMP_COLUMNS.get(table, ()):
        return parse_iso_dt(value) if isinstance(value, str) else value
    if column in DATE_COLUMNS.get(table, ()):
        return parse_iso_date(value) if isinstance(value, str) else value
    return value


def to_db_row(table: str, row: dict) -> dict:
    return {
        column: to_db_value(table, column, value)
        for column, value in row.items()
    }


def _row(model, table: str, obj) -> dict:
    out: dict = {}
    for column in TABLE_COLUMNS[table]:
        value = getattr(obj, column)
        if column in TIMESTAMP_COLUMNS.get(table, ()):
            value = format_ts(value)
        elif column in DATE_COLUMNS.get(table, ()):
            value = format_date(value)
        out[column] = value
    return out


def member_row(m: Member) -> dict:
    return _row(Member, "members", m)


def lease_row(l: Lease) -> dict:
    return _row(Lease, "leases", l)


def invoice_row(i: Invoice) -> dict:
    return _row(Invoice, "invoices", i)


def audit_row(a: AuditEvent) -> dict:
    return _row(AuditEvent, "audit_events", a)


def outbox_row(o: OutboxEvent) -> dict:
    return _row(OutboxEvent, "outbox_events", o)


class PgTx:
    """One PostgreSQL transaction exposing the same interface as SqliteTx."""

    def __init__(self, session: Session, for_update: bool = True):
        self.s = session
        self.for_update = for_update

    # ---- sequence allocation (atomic, concurrency-safe) ----
    def _ensure_counter(self, name: str) -> None:
        stmt = pg_insert(Counter).values(name=name, value=0).on_conflict_do_nothing(
            index_elements=["name"]
        )
        self.s.execute(stmt)

    def next_seq(self, name: str) -> int:
        self._ensure_counter(name)
        stmt = (
            update(Counter)
            .where(Counter.name == name)
            .values(value=Counter.value + 1)
            .returning(Counter.value)
        )
        value = self.s.execute(stmt).scalar_one()
        return int(value)

    def peek_seq(self, name: str) -> int:
        """Current counter value, locking the row when in a write tx."""
        stmt = select(Counter.value).where(Counter.name == name)
        if self.for_update:
            stmt = stmt.with_for_update()
        value = self.s.execute(stmt).scalar_one_or_none()
        if value is None:
            self._ensure_counter(name)
            value = self.s.execute(stmt).scalar_one()
        return int(value)

    def set_seq(self, name: str, value: int) -> None:
        self._ensure_counter(name)
        self.s.execute(
            update(Counter).where(Counter.name == name).values(value=int(value))
        )

    # ---- reads ----
    def _first(self, model, *criteria):
        stmt = select(model).where(*criteria)
        if self.for_update:
            stmt = stmt.with_for_update()
        return self.s.execute(stmt).scalars().first()

    def _all(self, model, *criteria):
        stmt = select(model).where(*criteria)
        return self.s.execute(stmt).scalars().all()

    def get_member(self, member_id: str) -> dict | None:
        m = self._first(Member, Member.id == member_id, Member.deleted_at.is_(None))
        return member_row(m) if m is not None else None

    def get_lease(self, lease_id: str) -> dict | None:
        l = self._first(Lease, Lease.id == lease_id)
        return lease_row(l) if l is not None else None

    def get_invoice(self, invoice_id: str) -> dict | None:
        i = self._first(Invoice, Invoice.id == invoice_id, Invoice.deleted_at.is_(None))
        return invoice_row(i) if i is not None else None

    def get_invoice_by_period(
        self, lease_id: str, period_start: str, period_end: str
    ) -> dict | None:
        i = self._first(
            Invoice,
            Invoice.lease_id == lease_id,
            Invoice.period_start == parse_iso_date(period_start),
            Invoice.period_end == parse_iso_date(period_end),
            Invoice.deleted_at.is_(None),
        )
        return invoice_row(i) if i is not None else None

    def active_leases_for_member(self, member_id: str) -> list[dict]:
        rows = self._all(Lease, Lease.member_id == member_id, Lease.status == "active")
        return [lease_row(l) for l in rows]

    def invoices_for_lease(self, lease_id: str) -> list[dict]:
        rows = self._all(
            Invoice, Invoice.lease_id == lease_id, Invoice.deleted_at.is_(None)
        )
        return [invoice_row(i) for i in rows]

    def overlapping_active_leases(
        self, member_id: str, start_date: str, end_date: str
    ) -> list[dict]:
        rows = self._all(
            Lease,
            Lease.member_id == member_id,
            Lease.status == "active",
            Lease.start_date <= parse_iso_date(end_date),
            Lease.end_date >= parse_iso_date(start_date),
        )
        return [lease_row(l) for l in rows]

    # ---- writes ----
    def insert_member(self, row: dict) -> None:
        self.s.add(Member(**to_db_row("members", row)))

    def insert_lease(self, row: dict) -> None:
        self.s.add(Lease(**to_db_row("leases", row)))

    def insert_invoice(self, row: dict) -> None:
        self.s.add(Invoice(**to_db_row("invoices", row)))

    def insert_audit(self, row: dict) -> None:
        self.s.add(AuditEvent(**to_db_row("audit_events", row)))

    def insert_outbox(self, row: dict) -> None:
        self.s.add(OutboxEvent(**to_db_row("outbox_events", row)))

    def _update(self, model, table: str, key: str, key_value: str, changes: dict) -> None:
        obj = self.s.get(model, key_value)
        if obj is None:
            raise LookupError(f"{table} {key_value} not found")
        for column, value in to_db_row(table, changes).items():
            setattr(obj, column, value)
        self.s.flush()

    def update_member(self, member_id: str, changes: dict) -> None:
        self._update(Member, "members", "id", member_id, changes)

    def update_lease(self, lease_id: str, changes: dict) -> None:
        self._update(Lease, "leases", "id", lease_id, changes)

    def update_invoice(self, invoice_id: str, changes: dict) -> None:
        self._update(Invoice, "invoices", "id", invoice_id, changes)


def _is_retryable(exc: Exception) -> bool:
    orig = getattr(exc, "orig", None)
    code = getattr(orig, "sqlstate", None) or getattr(orig, "pgcode", None)
    return code in {"40001", "40P01"}


class PostgresStore:
    """v2 store bound to one PostgreSQL database (schema managed by Alembic)."""

    backend = "postgres"

    def __init__(self, url: str):
        self.url = normalize_pg_url(url)
        self.engine = create_engine(
            self.url,
            future=True,
            pool_pre_ping=True,
            pool_size=20,
            max_overflow=30,
            pool_timeout=30,
            connect_args={"connect_timeout": 10},
        )
        self._Session = sessionmaker(bind=self.engine, expire_on_commit=False)

    def write(self, fn: Callable[[PgTx], Any]) -> Any:
        attempts = 4
        for attempt in range(attempts):
            with self._Session() as s:
                tx = PgTx(s, for_update=True)
                try:
                    result = fn(tx)
                    s.flush()
                    s.commit()
                    return result
                except OperationalError as exc:
                    s.rollback()
                    if _is_retryable(exc) and attempt + 1 < attempts:
                        time.sleep(0.02 * (attempt + 1))
                        continue
                    raise
                except Exception:
                    s.rollback()
                    raise
        raise RuntimeError("unreachable")

    def _read(self, fn: Callable[[PgTx], Any]) -> Any:
        with self._Session() as s:
            return fn(PgTx(s, for_update=False))

    def get_member(self, member_id: str) -> dict | None:
        return self._read(lambda tx: tx.get_member(member_id))

    def get_lease(self, lease_id: str) -> dict | None:
        return self._read(lambda tx: tx.get_lease(lease_id))

    def get_invoice(self, invoice_id: str) -> dict | None:
        return self._read(lambda tx: tx.get_invoice(invoice_id))

    def get_invoice_by_period(
        self, lease_id: str, period_start: str, period_end: str
    ) -> dict | None:
        return self._read(
            lambda tx: tx.get_invoice_by_period(lease_id, period_start, period_end)
        )

    def check_available(self) -> None:
        """Raise if PostgreSQL cannot be reached or the schema is missing."""
        with self.engine.connect() as conn:
            conn.execute(text("SELECT 1"))
            for table in TABLE_NAMES:
                exists = conn.execute(
                    text("SELECT to_regclass(:name)"), {"name": table}
                ).scalar()
                if exists is None:
                    raise RuntimeError(f"missing table {table}")

    def close(self) -> None:
        self.engine.dispose()
