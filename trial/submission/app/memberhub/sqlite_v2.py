"""Concurrency-safe SQLite store used by the v2 runtime.

It extends the untouched v1 SqliteStore: identical schema, identical row
shape and identical public methods. The only change is that write
transactions take the SQLite write lock up front (BEGIN IMMEDIATE) so that
parallel writers queue behind the busy timeout instead of failing with
"database is locked" when upgrading a read transaction.
"""
from __future__ import annotations

from typing import Any, Callable

from .v1_store import SqliteStore, SqliteTx


class SafeSqliteStore(SqliteStore):
    backend = "sqlite"

    def begin_write(self):
        """Open a session whose transaction already holds the write lock."""
        session = self._Session()
        try:
            session.connection().exec_driver_sql("BEGIN IMMEDIATE")
        except Exception:
            session.close()
            raise
        return session

    def write(self, fn: Callable[[SqliteTx], Any]) -> Any:
        session = self.begin_write()
        try:
            tx = SqliteTx(session)
            try:
                result = fn(tx)
                session.commit()
                return result
            except Exception:
                session.rollback()
                raise
        finally:
            session.close()
