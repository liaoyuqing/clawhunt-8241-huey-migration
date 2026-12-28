"""Runtime backend selection: SQLite only, dual write, or PostgreSQL only."""
from __future__ import annotations

import json
import os
import tempfile
import threading
from pathlib import Path

from .config import APP_ROOT, sqlite_db_url
from .pg_store import PgStore, PgTx
from .v1_store import SqliteStore, SqliteTx

ALLOWED_STATES = {
    ("sqlite", "sqlite"),
    ("sqlite", "dual"),
    ("postgres", "dual"),
    ("postgres", "postgres"),
}
READ_BACKENDS = ("sqlite", "postgres")
WRITE_BACKENDS = ("sqlite", "dual", "postgres")
DEFAULT_STATE = {"read_backend": "sqlite", "write_backend": "sqlite"}


def state_file_path() -> Path:
    raw = os.environ.get("MEMBERHUB_STATE_FILE")
    return Path(raw) if raw else (APP_ROOT / "data" / "backends.json")


def validate_state(state: dict) -> dict:
    read = state.get("read_backend")
    write = state.get("write_backend")
    if read not in READ_BACKENDS or write not in WRITE_BACKENDS:
        raise ValueError(f"invalid backend state: {state!r}")
    if (read, write) not in ALLOWED_STATES:
        raise ValueError(
            f"unsupported backend combination read={read} write={write}; "
            "allowed: sqlite/sqlite, sqlite/dual, postgres/dual, postgres/postgres"
        )
    return {"read_backend": read, "write_backend": write}


def load_state() -> dict:
    path = state_file_path()
    if not path.exists():
        return dict(DEFAULT_STATE)
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ValueError(f"state file {path} is not valid JSON: {exc}") from exc
    if not isinstance(raw, dict):
        raise ValueError(f"state file {path} must contain a JSON object")
    return validate_state(raw)


def save_state(state: dict) -> dict:
    clean = validate_state(state)
    path = state_file_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix="backends.", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(clean, fh, sort_keys=True)
            fh.write("\n")
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)
    return clean


class DualStore:
    """Write the same command to SQLite and PostgreSQL inside one critical section."""

    backend = "dual"

    def __init__(self, sqlite: SqliteStore, pg: PgStore, read_store):
        self.sqlite = sqlite
        self.pg = pg
        self.read_store = read_store

    def write(self, fn):
        with self.sqlite._write_lock:
            with self.sqlite._Session() as s1, self.pg._Session() as s2:
                tx1 = SqliteTx(s1)
                tx2 = PgTx(s2, write=True)
                result = fn(tx1)
                fn(tx2)
                s2.commit()
                s1.commit()
                return result

    def get_member(self, member_id: str) -> dict | None:
        return self.read_store.get_member(member_id)

    def get_lease(self, lease_id: str) -> dict | None:
        return self.read_store.get_lease(lease_id)

    def get_invoice(self, invoice_id: str) -> dict | None:
        return self.read_store.get_invoice(invoice_id)

    def get_invoice_by_period(self, lease_id: str, period_start: str, period_end: str) -> dict | None:
        return self.read_store.get_invoice_by_period(lease_id, period_start, period_end)


class StoreManager:
    def __init__(self, sqlite_url: str | None = None, pg_url: str | None = None):
        self.sqlite = SqliteStore(sqlite_url or sqlite_db_url())
        self._pg_url = pg_url
        self._pg: PgStore | None = None
        self._pg_lock = threading.Lock()

    def pg(self) -> PgStore:
        if not self._pg_url:
            raise RuntimeError("MEMBERHUB_PG_URL is not configured")
        if self._pg is None:
            with self._pg_lock:
                if self._pg is None:
                    self._pg = PgStore(self._pg_url)
        return self._pg

    def resolve(self):
        state = load_state()
        read, write = state["read_backend"], state["write_backend"]
        read_store = self.sqlite if read == "sqlite" else self.pg()
        if write == "sqlite":
            write_store = self.sqlite
        elif write == "postgres":
            write_store = self.pg()
        else:
            write_store = DualStore(self.sqlite, self.pg(), read_store)
        return state, read_store, write_store
