"""Shared helpers for the Huey 3.0.3 -> PostgreSQL upgrade + online migration suite."""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

import psycopg
import pytest

PG_DSN = os.environ.get("HUEY_PG_DSN", "postgresql://memberhub@db:5432/memberhub")
SEED = "/app/data/seed_huey.sqlite"
WORK = Path("/tmp/huey_mig_tests")
WORK.mkdir(parents=True, exist_ok=True)

COLS = {
    "task": ["id", "queue", "data", "priority"],
    "schedule": ["id", "queue", "data", "timestamp"],
    "kv": ["queue", "key", "value"],
    "counter": ["queue", "key", "value"],
}
TABLES = ("task", "schedule", "kv", "counter")
SEED_COUNTS = {"task": 480, "schedule": 120, "kv": 200, "counter": 4}


@pytest.fixture(scope="session", autouse=True)
def required_upgrade_present():
    """An untouched 3.0.3 baseline has neither PostgresHuey nor huey.migration."""
    from huey import PostgresHuey  # noqa: F401
    from huey.storage import PostgresStorage  # noqa: F401
    import huey.migration as migration
    assert hasattr(migration, "open_storage") and hasattr(migration, "backfill")
    assert hasattr(migration, "MigratingStorage")


def uid(tag: str) -> str:
    return "%s%s" % (tag, uuid.uuid4().hex[:8])


def cli_env(**overrides) -> dict:
    env = dict(os.environ)
    env["HUEY_PG_DSN"] = PG_DSN
    for key in ("HUEY_STATE_FILE", "HUEY_BACKFILL_REPORT", "HUEY_SQLITE_PATH", "HUEY_TABLE_PREFIX"):
        env.pop(key, None)
    env.update({k: str(v) for k, v in overrides.items()})
    return env


TRANSIENT_DB = ("server closed the connection unexpectedly", "connection refused", "could not connect to server", "the database system is starting up", "the database system is shutting down", "ssl connection has been closed unexpectedly", "connection already closed")


def run_cli(args: list[str], env: dict | None = None, check: bool = True, timeout: int = 180) -> subprocess.CompletedProcess:
    proc = None
    for attempt in range(5):
        proc = subprocess.run([sys.executable, "-m", "huey.migration"] + args, cwd="/app",
                              env=env or cli_env(), capture_output=True, text=True, timeout=timeout)
        if proc.returncode == 0 or not any(m in (proc.stderr or "").lower() for m in TRANSIENT_DB):
            break
        time.sleep(1.0 + attempt)
    if check and proc.returncode != 0:
        raise AssertionError("cli failed rc=%s: %s\nstdout=%s\nstderr=%s" % (
            proc.returncode, args, proc.stdout[-600:], proc.stderr[-1200:]))
    return proc


class Case:
    def __init__(self, tag: str):
        self.prefix = uid(tag)
        self.sqlite = str(WORK / (self.prefix + ".sqlite"))
        self.state = str(WORK / (self.prefix + ".state.json"))
        self.report = str(WORK / (self.prefix + ".report.json"))

    def copy_seed(self) -> "Case":
        shutil.copyfile(SEED, self.sqlite)
        return self

    def empty_sqlite(self) -> "Case":
        if os.path.exists(self.sqlite):
            os.unlink(self.sqlite)
        return self

    def empty_db(self) -> "Case":
        from huey.storage import SqliteStorage
        self.empty_sqlite()
        SqliteStorage(name="app", filename=self.sqlite).close()
        return self

    def backfill(self, expect: int = 0, extra: list[str] | None = None) -> subprocess.CompletedProcess:
        args = ["backfill", "--sqlite", self.sqlite, "--pg-dsn", PG_DSN,
                "--table-prefix", self.prefix, "--report", self.report] + (extra or [])
        return run_cli(args, check=False) if expect not in (0,) else run_cli(args)

    def cutover(self, read: str, write: str, expect: int = 0, env: dict | None = None) -> subprocess.CompletedProcess:
        args = ["cutover", "--read", read, "--write", write, "--state", self.state]
        proc = run_cli(args, env=env, check=False)
        assert proc.returncode == expect, (proc.returncode, proc.stderr[-500:])
        return proc

    def store(self, name: str = "huey", **kwargs):
        from huey.migration import open_storage
        return open_storage(name=name, sqlite_path=self.sqlite, pg_dsn=PG_DSN,
                            state_path=self.state, table_prefix=self.prefix, **kwargs)

    def report_json(self) -> dict:
        return json.loads(Path(self.report).read_text(encoding="utf-8"))


@pytest.fixture()
def case() -> Case:
    return Case("t")


def _hex(value):
    if isinstance(value, memoryview):
        return bytes(value).hex()
    if isinstance(value, (bytes, bytearray)):
        return bytes(value).hex()
    return value


def _text(value):
    if isinstance(value, memoryview):
        return bytes(value).decode("utf-8")
    if isinstance(value, (bytes, bytearray)):
        return bytes(value).decode("utf-8")
    return value


def canon(table: str, values) -> dict:
    if table == "task":
        return {"id": int(values[0]), "queue": _text(values[1]), "data": _hex(values[2]), "priority": float(values[3])}
    if table == "schedule":
        return {"id": int(values[0]), "queue": _text(values[1]), "data": _hex(values[2]), "timestamp": float(values[3])}
    if table == "kv":
        return {"queue": _text(values[0]), "key": _text(values[1]), "value": _hex(values[2])}
    return {"queue": _text(values[0]), "key": _text(values[1]), "value": int(values[2])}


def _order(table: str) -> str:
    return "id" if table in ("task", "schedule") else "queue, key"


def sqlite_rows(sqlite_path: str, table: str) -> list[dict]:
    conn = sqlite3.connect("file:%s?mode=ro" % sqlite_path, uri=True)
    try:
        rows = conn.execute("select %s from %s order by %s" % (", ".join(COLS[table]), table, _order(table))).fetchall()
    finally:
        conn.close()
    return [canon(table, r) for r in rows]


def _retry_db(fn):
    last = None
    for attempt in range(5):
        try:
            return fn()
        except Exception as exc:  # noqa: BLE001 - transient container DB blips
            last = exc
            time.sleep(0.8 + attempt)
    raise last


def pg_rows(prefix: str, table: str) -> list[dict]:
    def op():
        with psycopg.connect(PG_DSN, autocommit=True) as conn:
            rows = conn.execute("select %s from %s_%s order by %s" % (
                ", ".join(COLS[table]), prefix, table, _order(table))).fetchall()
        return [canon(table, r) for r in rows]
    return _retry_db(op)


def digest(rows: list[dict]) -> str:
    lines = [json.dumps(r, sort_keys=True, separators=(",", ":"), ensure_ascii=False) for r in rows]
    body = "\n".join(lines) + ("\n" if lines else "")
    return hashlib.sha256(body.encode("utf-8")).hexdigest()


def assert_parity(sqlite_path: str, prefix: str, tables=TABLES) -> None:
    for table in tables:
        src, tgt = sqlite_rows(sqlite_path, table), pg_rows(prefix, table)
        assert src == tgt, "row mismatch in %s" % table
        assert digest(src) == digest(tgt), table


def pg_scalar(sql: str, params=None):
    def op():
        with psycopg.connect(PG_DSN, autocommit=True) as conn:
            return conn.execute(sql, params).fetchone()[0]
    return _retry_db(op)


def pg_exec(sql: str, params=None):
    def op():
        with psycopg.connect(PG_DSN, autocommit=True) as conn:
            return conn.execute(sql, params).rowcount
    return _retry_db(op)


def now() -> datetime:
    return datetime(2026, 12, 28, 12, 0, 0, tzinfo=timezone.utc)