"""Dual-write store: one command applied to SQLite and PostgreSQL together.

A single _DualTx wraps both transactions. Reads are served by the active read
backend and mirrored on the other store (which also acquires its row locks);
writes are issued to both. Sequence IDs are allocated once (max of both
counters + 1) and written to both counters, so both databases receive the
same IDs, audit rows, outbox rows and counter values. Both transactions are
flushed before either commit so constraint failures roll both back.
"""
from __future__ import annotations

import threading
from typing import Any, Callable

from .v1_models import Counter
from .v1_store import SqliteTx
from .v2_store import PgTx

LIST_READS = {
    "active_leases_for_member",
    "invoices_for_lease",
    "overlapping_active_leases",
}
SINGLE_READS = {
    "get_member",
    "get_lease",
    "get_invoice",
    "get_invoice_by_period",
}


class BackendDivergenceError(RuntimeError):
    """The two stores disagree, so a dual write cannot be applied safely."""


def _sorted_rows(rows: list[dict]) -> list[dict]:
    return sorted(rows, key=lambda row: row.get("id", ""))


class _DualTx:
    def __init__(self, sqlite_tx: SqliteTx, pg_tx: PgTx, primary: str):
        self.sqlite = sqlite_tx
        self.pg = pg_tx
        self.primary_kind = primary
        self.primary = sqlite_tx if primary == "sqlite" else pg_tx
        self.secondary = pg_tx if primary == "sqlite" else sqlite_tx

    # ---- sequences ----
    def _sqlite_peek(self, name: str) -> int:
        row = self.sqlite.s.get(Counter, name)
        return int(row.value) if row is not None else 0

    def _sqlite_set(self, name: str, value: int) -> None:
        row = self.sqlite.s.get(Counter, name)
        if row is None:
            self.sqlite.s.add(Counter(name=name, value=int(value)))
        else:
            row.value = int(value)
        self.sqlite.s.flush()

    def next_seq(self, name: str) -> int:
        sqlite_value = self._sqlite_peek(name)
        pg_value = self.pg.peek_seq(name)
        value = max(sqlite_value, pg_value) + 1
        self._sqlite_set(name, value)
        self.pg.set_seq(name, value)
        return value

    # ---- reads ----
    def _read(self, method: str, *args: Any):
        primary_value = getattr(self.primary, method)(*args)
        secondary_value = getattr(self.secondary, method)(*args)
        if method in LIST_READS:
            if _sorted_rows(primary_value) != _sorted_rows(secondary_value):
                raise BackendDivergenceError(f"stores disagree on {method}")
        elif primary_value != secondary_value:
            raise BackendDivergenceError(f"stores disagree on {method}")
        return primary_value

    def get_member(self, member_id: str) -> dict | None:
        return self._read("get_member", member_id)

    def get_lease(self, lease_id: str) -> dict | None:
        return self._read("get_lease", lease_id)

    def get_invoice(self, invoice_id: str) -> dict | None:
        return self._read("get_invoice", invoice_id)

    def get_invoice_by_period(
        self, lease_id: str, period_start: str, period_end: str
    ) -> dict | None:
        return self._read("get_invoice_by_period", lease_id, period_start, period_end)

    def active_leases_for_member(self, member_id: str) -> list[dict]:
        return self._read("active_leases_for_member", member_id)

    def invoices_for_lease(self, lease_id: str) -> list[dict]:
        return self._read("invoices_for_lease", lease_id)

    def overlapping_active_leases(
        self, member_id: str, start_date: str, end_date: str
    ) -> list[dict]:
        return self._read("overlapping_active_leases", member_id, start_date, end_date)

    # ---- writes (both stores, same values) ----
    def insert_member(self, row: dict) -> None:
        self.sqlite.insert_member(row)
        self.pg.insert_member(row)

    def insert_lease(self, row: dict) -> None:
        self.sqlite.insert_lease(row)
        self.pg.insert_lease(row)

    def insert_invoice(self, row: dict) -> None:
        self.sqlite.insert_invoice(row)
        self.pg.insert_invoice(row)

    def insert_audit(self, row: dict) -> None:
        self.sqlite.insert_audit(row)
        self.pg.insert_audit(row)

    def insert_outbox(self, row: dict) -> None:
        self.sqlite.insert_outbox(row)
        self.pg.insert_outbox(row)

    def update_member(self, member_id: str, changes: dict) -> None:
        self.sqlite.update_member(member_id, changes)
        self.pg.update_member(member_id, changes)

    def update_lease(self, lease_id: str, changes: dict) -> None:
        self.sqlite.update_lease(lease_id, changes)
        self.pg.update_lease(lease_id, changes)

    def update_invoice(self, invoice_id: str, changes: dict) -> None:
        self.sqlite.update_invoice(invoice_id, changes)
        self.pg.update_invoice(invoice_id, changes)


class DualStore:
    """Store that runs every command against SQLite and PostgreSQL."""

    backend = "dual"

    def __init__(
        self, sqlite_store, postgres_store, primary: str = "sqlite", lock=None
    ):
        if primary not in ("sqlite", "postgres"):
            raise ValueError("primary must be sqlite or postgres")
        self.sqlite = sqlite_store
        self.postgres = postgres_store
        self.primary = primary
        # Share one re-entrant lock between all dual stores of a process.
        self._lock = lock if lock is not None else threading.RLock()

    def _primary_store(self):
        return self.sqlite if self.primary == "sqlite" else self.postgres

    def write(self, fn: Callable[[_DualTx], Any]) -> Any:
        # The process-local lock keeps the two commits of one command together;
        # SQLite BEGIN IMMEDIATE serializes writers across processes as well.
        with self._lock:
            sqlite_session = self.sqlite.begin_write()
            pg_session = self.postgres._Session()
            try:
                sqlite_tx = SqliteTx(sqlite_session)
                pg_tx = PgTx(pg_session, for_update=True)
                tx = _DualTx(sqlite_tx, pg_tx, self.primary)
                result = fn(tx)
                sqlite_session.flush()
                pg_session.flush()
                sqlite_session.commit()
                pg_session.commit()
                return result
            except Exception:
                try:
                    sqlite_session.rollback()
                except Exception:
                    pass
                try:
                    pg_session.rollback()
                except Exception:
                    pass
                raise
            finally:
                try:
                    sqlite_session.close()
                except Exception:
                    pass
                try:
                    pg_session.close()
                except Exception:
                    pass

    def _read(self, method: str, *args: Any):
        return getattr(self._primary_store(), method)(*args)

    def get_member(self, member_id: str) -> dict | None:
        return self._read("get_member", member_id)

    def get_lease(self, lease_id: str) -> dict | None:
        return self._read("get_lease", lease_id)

    def get_invoice(self, invoice_id: str) -> dict | None:
        return self._read("get_invoice", invoice_id)

    def get_invoice_by_period(
        self, lease_id: str, period_start: str, period_end: str
    ) -> dict | None:
        return self._read("get_invoice_by_period", lease_id, period_start, period_end)
