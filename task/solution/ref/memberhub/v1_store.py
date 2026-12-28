"""SQLite persistence (v1). Row dicts use ISO strings and integer cents."""
from __future__ import annotations

import threading
from typing import Any, Callable

from sqlalchemy import create_engine, event, select
from sqlalchemy.orm import Session, sessionmaker

from .v1_models import (
    AuditEvent,
    Counter,
    Invoice,
    Lease,
    Member,
    OutboxEvent,
    V1Base,
)

COUNTER_NAMES = ("member", "lease", "invoice", "audit", "outbox")


def member_row(m: Member) -> dict:
    return {
        "id": m.id,
        "name": m.name,
        "tier": m.tier,
        "status": m.status,
        "seat_limit": m.seat_limit,
        "created_at": m.created_at,
        "updated_at": m.updated_at,
        "deleted_at": m.deleted_at,
    }


def lease_row(l: Lease) -> dict:
    return {
        "id": l.id,
        "member_id": l.member_id,
        "unit_count": l.unit_count,
        "start_date": l.start_date,
        "end_date": l.end_date,
        "billing_day": l.billing_day,
        "daily_rate_cents": l.daily_rate_cents,
        "status": l.status,
        "created_at": l.created_at,
        "updated_at": l.updated_at,
    }


def invoice_row(i: Invoice) -> dict:
    return {
        "id": i.id,
        "invoice_no": i.invoice_no,
        "lease_id": i.lease_id,
        "member_id": i.member_id,
        "period_start": i.period_start,
        "period_end": i.period_end,
        "days": i.days,
        "subtotal_cents": i.subtotal_cents,
        "discount_cents": i.discount_cents,
        "amount_cents": i.amount_cents,
        "status": i.status,
        "issued_at": i.issued_at,
        "due_date": i.due_date,
        "paid_at": i.paid_at,
        "created_at": i.created_at,
        "updated_at": i.updated_at,
        "deleted_at": i.deleted_at,
    }


class SqliteTx:
    """One SQLite transaction; all reads and writes of a command go through it."""

    def __init__(self, session: Session):
        self.s = session

    def next_seq(self, name: str) -> int:
        row = self.s.get(Counter, name)
        if row is None:
            row = Counter(name=name, value=0)
            self.s.add(row)
        row.value = int(row.value) + 1
        self.s.flush()
        return int(row.value)

    def get_member(self, member_id: str) -> dict | None:
        m = self.s.get(Member, member_id)
        if m is None or m.deleted_at is not None:
            return None
        return member_row(m)

    def get_lease(self, lease_id: str) -> dict | None:
        l = self.s.get(Lease, lease_id)
        return lease_row(l) if l is not None else None

    def get_invoice(self, invoice_id: str) -> dict | None:
        i = self.s.get(Invoice, invoice_id)
        if i is None or i.deleted_at is not None:
            return None
        return invoice_row(i)

    def get_invoice_by_period(
        self, lease_id: str, period_start: str, period_end: str
    ) -> dict | None:
        stmt = select(Invoice).where(
            Invoice.lease_id == lease_id,
            Invoice.period_start == period_start,
            Invoice.period_end == period_end,
            Invoice.deleted_at.is_(None),
        )
        i = self.s.execute(stmt).scalars().first()
        return invoice_row(i) if i is not None else None

    def active_leases_for_member(self, member_id: str) -> list[dict]:
        stmt = select(Lease).where(Lease.member_id == member_id, Lease.status == "active")
        return [lease_row(l) for l in self.s.execute(stmt).scalars().all()]

    def invoices_for_lease(self, lease_id: str) -> list[dict]:
        stmt = select(Invoice).where(
            Invoice.lease_id == lease_id, Invoice.deleted_at.is_(None)
        )
        return [invoice_row(i) for i in self.s.execute(stmt).scalars().all()]

    def overlapping_active_leases(
        self, member_id: str, start_date: str, end_date: str
    ) -> list[dict]:
        stmt = select(Lease).where(
            Lease.member_id == member_id,
            Lease.status == "active",
            Lease.start_date <= end_date,
            Lease.end_date >= start_date,
        )
        return [lease_row(l) for l in self.s.execute(stmt).scalars().all()]

    def insert_member(self, row: dict) -> None:
        self.s.add(Member(**row))

    def insert_lease(self, row: dict) -> None:
        self.s.add(Lease(**row))

    def insert_invoice(self, row: dict) -> None:
        self.s.add(Invoice(**row))

    def insert_audit(self, row: dict) -> None:
        self.s.add(AuditEvent(**row))

    def insert_outbox(self, row: dict) -> None:
        self.s.add(OutboxEvent(**row))

    def update_member(self, member_id: str, changes: dict) -> None:
        m = self.s.get(Member, member_id)
        for key, value in changes.items():
            setattr(m, key, value)
        self.s.flush()

    def update_lease(self, lease_id: str, changes: dict) -> None:
        l = self.s.get(Lease, lease_id)
        for key, value in changes.items():
            setattr(l, key, value)
        self.s.flush()

    def update_invoice(self, invoice_id: str, changes: dict) -> None:
        i = self.s.get(Invoice, invoice_id)
        for key, value in changes.items():
            setattr(i, key, value)
        self.s.flush()


class SqliteStore:
    """v1 store bound to one SQLite database file."""

    backend = "sqlite"

    def __init__(self, url: str):
        self.url = url
        self._write_lock = threading.Lock()
        self.engine = create_engine(
            url,
            connect_args={"check_same_thread": False, "timeout": 30},
            future=True,
        )

        @event.listens_for(self.engine, "connect")
        def _fk_on(dbapi_conn, _record):
            cur = dbapi_conn.cursor()
            cur.execute("PRAGMA foreign_keys=ON")
            cur.close()

        V1Base.metadata.create_all(self.engine)
        self._Session = sessionmaker(bind=self.engine, expire_on_commit=False)
        self._seed_counters()

    def _seed_counters(self) -> None:
        with self._Session() as s:
            for name in COUNTER_NAMES:
                if s.get(Counter, name) is None:
                    s.add(Counter(name=name, value=0))
            s.commit()

    def write(self, fn: Callable[[SqliteTx], Any]) -> Any:
        with self._write_lock:
            with self._Session() as s:
                tx = SqliteTx(s)
                try:
                    result = fn(tx)
                    s.commit()
                    return result
                except Exception:
                    s.rollback()
                    raise

    def ping(self) -> bool:
        with self._Session() as s:
            s.execute(select(1))
            return True

    def get_member(self, member_id: str) -> dict | None:
        with self._Session() as s:
            return SqliteTx(s).get_member(member_id)

    def get_lease(self, lease_id: str) -> dict | None:
        with self._Session() as s:
            return SqliteTx(s).get_lease(lease_id)

    def get_invoice(self, invoice_id: str) -> dict | None:
        with self._Session() as s:
            return SqliteTx(s).get_invoice(invoice_id)

    def get_invoice_by_period(
        self, lease_id: str, period_start: str, period_end: str
    ) -> dict | None:
        with self._Session() as s:
            return SqliteTx(s).get_invoice_by_period(lease_id, period_start, period_end)

    def close(self) -> None:
        self.engine.dispose()
