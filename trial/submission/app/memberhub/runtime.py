"""Runtime backend state and store resolution.

The state file is read on every request so backend switches apply without a
restart. Only four (read, write) pairs are valid:
  sqlite/sqlite, sqlite/dual, postgres/dual, postgres/postgres.
"""
from __future__ import annotations

import json
import os
import tempfile
import threading
from pathlib import Path
from typing import Any

from sqlalchemy import text

from .config import normalize_pg_url, pg_url, sqlite_db_url, state_file_path
from .dual import DualStore
from .sqlite_v2 import SafeSqliteStore
from .v2_store import PostgresStore

ALLOWED_PAIRS = frozenset(
    {
        ("sqlite", "sqlite"),
        ("sqlite", "dual"),
        ("postgres", "dual"),
        ("postgres", "postgres"),
    }
)
DEFAULT_STATE = {"read_backend": "sqlite", "write_backend": "sqlite"}


class BackendError(Exception):
    """The configured backend pair is invalid or unavailable."""

    def __init__(self, detail: str):
        super().__init__(detail)
        self.detail = detail


def validate_state(state: dict) -> None:
    pair = (state.get("read_backend"), state.get("write_backend"))
    if pair not in ALLOWED_PAIRS:
        raise BackendError("invalid_backend_state")


def read_state(path: str | os.PathLike | None = None) -> dict:
    target = Path(path) if path is not None else state_file_path()
    try:
        raw = target.read_text(encoding="utf-8")
    except FileNotFoundError:
        return dict(DEFAULT_STATE)
    except OSError as exc:
        raise BackendError("backend_state_unreadable") from exc
    try:
        data = json.loads(raw)
    except (ValueError, TypeError) as exc:
        raise BackendError("invalid_backend_state") from exc
    if not isinstance(data, dict):
        raise BackendError("invalid_backend_state")
    state = {
        "read_backend": data.get("read_backend"),
        "write_backend": data.get("write_backend"),
    }
    validate_state(state)
    return state


def write_state(state: dict, path: str | os.PathLike | None = None) -> dict:
    """Validate and atomically replace the backend state file."""
    validate_state(state)
    target = Path(path) if path is not None else state_file_path()
    clean = {
        "read_backend": state["read_backend"],
        "write_backend": state["write_backend"],
    }
    target.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(clean, ensure_ascii=False, separators=(",", ":"))
    fd, tmp_name = tempfile.mkstemp(
        prefix=target.name + ".", suffix=".tmp", dir=str(target.parent)
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, target)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise
    return clean


class Runtime:
    """Owns the SQLite store and lazily creates the PostgreSQL store."""

    def __init__(self):
        self.sqlite = SafeSqliteStore(sqlite_db_url())
        self._pg_store: PostgresStore | None = None
        self._pg_url: str | None = None
        self._pg_lock = threading.Lock()
        self._dual_lock = threading.RLock()

    def _pg(self) -> PostgresStore:
        url = pg_url()
        if not url:
            raise BackendError("postgres_unavailable")
        normalized = normalize_pg_url(url)
        with self._pg_lock:
            if self._pg_store is None or self._pg_url != normalized:
                try:
                    store = PostgresStore(normalized)
                except Exception as exc:
                    raise BackendError("postgres_unavailable") from exc
                old = self._pg_store
                self._pg_store = store
                self._pg_url = normalized
                if old is not None:
                    try:
                        old.close()
                    except Exception:
                        pass
            return self._pg_store

    def state(self) -> dict:
        return read_state()

    def store_for_read(self, backend: str):
        if backend == "sqlite":
            return self.sqlite
        if backend == "postgres":
            return self._pg()
        raise BackendError("invalid_backend_state")

    def read_store(self):
        return self.store_for_read(self.state()["read_backend"])

    def write_store(self):
        state = self.state()
        write_backend = state["write_backend"]
        if write_backend == "sqlite":
            return self.sqlite
        pg = self._pg()
        if write_backend == "postgres":
            return pg
        return DualStore(
            self.sqlite, pg, primary=state["read_backend"], lock=self._dual_lock
        )

    def _check_read(self, state: dict) -> None:
        backend = state["read_backend"]
        store = self.store_for_read(backend)
        if backend == "sqlite":
            with store.engine.connect() as conn:
                conn.execute(text("SELECT 1"))
        else:
            store.check_available()

    def health(self) -> tuple[bool, dict | None, str | None]:
        """Return (ok, state, error_detail); never raises."""
        try:
            state = read_state()
        except BackendError as exc:
            return False, None, exc.detail
        try:
            self._check_read(state)
        except BackendError as exc:
            return False, state, exc.detail
        except Exception:
            return False, state, "read_backend_unavailable"
        return True, state, None
