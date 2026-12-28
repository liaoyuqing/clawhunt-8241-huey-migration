"""Shared helpers for the MemberHub v1->v2 migration grading suite."""
from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import subprocess
import sys
import time
from datetime import date, datetime, timezone
from pathlib import Path

import httpx
import pytest
import sqlalchemy as sa

APP = "/app"
APP_URL = os.environ.get("APP_URL", "http://app:8000")
PG_URL = os.environ["MEMBERHUB_PG_URL"]
SQLITE_PATH = os.environ.get("MEMBERHUB_SQLITE_PATH", "/app/data/memberhub.db")
STATE_FILE = os.environ.get("MEMBERHUB_STATE_FILE", "/app/data/backends.json")
NOW = os.environ.get("MEMBERHUB_NOW", "2026-12-28T09:00:00Z")

TABLE_COLUMNS: dict[str, list[str]] = {
    "members": ["id", "name", "tier", "status", "seat_limit", "created_at", "updated_at", "deleted_at"],
    "leases": ["id", "member_id", "unit_count", "start_date", "end_date", "billing_day", "daily_rate_cents", "status", "created_at", "updated_at"],
    "invoices": ["id", "invoice_no", "lease_id", "member_id", "period_start", "period_end", "days", "subtotal_cents", "discount_cents", "amount_cents", "status", "issued_at", "due_date", "paid_at", "created_at", "updated_at", "deleted_at"],
    "audit_events": ["id", "entity_type", "entity_id", "action", "actor", "payload", "created_at"],
    "outbox_events": ["id", "dedupe_key", "topic", "aggregate_type", "aggregate_id", "payload", "created_at", "published_at"],
    "counters": ["name", "value"],
}
TABLE_ORDER = ["members", "leases", "invoices", "audit_events", "outbox_events", "counters"]
TS_COLS = {"created_at", "updated_at", "deleted_at", "issued_at", "paid_at", "published_at"}
DATE_COLS = {"start_date", "end_date", "period_start", "period_end", "due_date"}

_engine = None


def engine() -> sa.Engine:
    global _engine
    if _engine is None:
        _engine = sa.create_engine(PG_URL, pool_pre_ping=True, future=True)
    return _engine


def cli_env() -> dict:
    env = dict(os.environ)
    env.setdefault("PYTHONPATH", APP)
    return env


def run_cli(args: list[str], check: bool = True, timeout: int = 180) -> subprocess.CompletedProcess:
    proc = subprocess.run(args, cwd=APP, env=cli_env(), capture_output=True, text=True, timeout=timeout)
    if check and proc.returncode != 0:
        raise AssertionError(
            f"command failed ({proc.returncode}): {' '.join(args)}\nstdout: {proc.stdout[-800:]}\nstderr: {proc.stderr[-1200:]}"
        )
    return proc


def wait_health(read: str, write: str, timeout: float = 20.0) -> dict:
    deadline = time.time() + timeout
    last = None
    while time.time() < deadline:
        try:
            r = httpx.get(APP_URL + "/healthz", timeout=3.0)
            last = r.json()
            if r.status_code == 200 and last.get("read_backend") == read and last.get("write_backend") == write:
                return last
        except Exception as exc:  # noqa: BLE001
            last = repr(exc)
        time.sleep(0.2)
    raise AssertionError(f"healthz never reported read={read} write={write}; last={last}")


def set_state(read: str, write: str, expect: int = 0) -> subprocess.CompletedProcess:
    proc = run_cli(
        [sys.executable, "-m", "memberhub.ops.cutover", "--read", read, "--write", write],
        check=False,
    )
    if expect == 0:
        if proc.returncode != 0:
            raise AssertionError(f"cutover {read}/{write} failed: {proc.stderr[-800:]}")
        wait_health(read, write)
    return proc


def state_on_disk() -> dict:
    return json.loads(Path(STATE_FILE).read_text(encoding="utf-8"))


@pytest.fixture(scope="session", autouse=True)
def prepared_environment():
    """Run the same setup any solver would run: migrate, backfill, cut over."""
    run_cli(["alembic", "-c", "alembic.ini", "upgrade", "head"])
    run_cli([sys.executable, "-m", "memberhub.ops.backfill"])
    run_cli([sys.executable, "-m", "memberhub.ops.cutover", "--read", "postgres", "--write", "dual"])
    wait_health("postgres", "dual")
    yield


@pytest.fixture()
def client():
    with httpx.Client(base_url=APP_URL, timeout=60.0) as c:
        yield c


def api() -> httpx.Client:
    return httpx.Client(base_url=APP_URL, timeout=90.0)


def _canon_value(value):
    if isinstance(value, datetime):
        dt = value if value.tzinfo else value.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    if isinstance(value, date):
        return value.isoformat()
    return value


def canonical_row(table: str, row: dict) -> dict:
    return {col: _canon_value(row[col]) for col in TABLE_COLUMNS[table]}


def _key(table: str) -> str:
    return "name" if table == "counters" else "id"


def sqlite_rows(table: str) -> list[dict]:
    conn = sqlite3.connect(f"file:{SQLITE_PATH}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        rows = conn.execute(f"SELECT * FROM {table} ORDER BY {_key(table)}").fetchall()
        return [canonical_row(table, dict(r)) for r in rows]
    finally:
        conn.close()


def sqlite_scalar(sql: str, params: tuple = ()):
    conn = sqlite3.connect(f"file:{SQLITE_PATH}?mode=ro", uri=True)
    try:
        return conn.execute(sql, params).fetchone()[0]
    finally:
        conn.close()


def pg_rows(table: str) -> list[dict]:
    cols = ", ".join(TABLE_COLUMNS[table])
    with engine().connect() as conn:
        conn.execute(sa.text("SET TIME ZONE 'UTC'"))
        rows = conn.execute(sa.text(f"SELECT {cols} FROM {table} ORDER BY {_key(table)}")).all()
    return [canonical_row(table, dict(r._mapping)) for r in rows]


def pg_scalar(sql: str, params: dict | None = None):
    with engine().connect() as conn:
        return conn.execute(sa.text(sql), params or {}).scalar_one()


def table_digest(table: str, rows: list[dict]) -> tuple[int, str]:
    lines = [
        json.dumps(canonical_row(table, r), sort_keys=True, separators=(",", ":"), ensure_ascii=False)
        for r in sorted(rows, key=lambda r: r[_key(table)])
    ]
    body = "\n".join(lines) + ("\n" if lines else "")
    return len(lines), hashlib.sha256(body.encode("utf-8")).hexdigest()


def create_member(client, name: str, tier: str = "silver", status: str = "active", seat_limit: int = 5) -> dict:
    r = client.post("/members", json={"name": name, "tier": tier, "status": status, "seat_limit": seat_limit})
    assert r.status_code == 201, r.text
    return r.json()


def create_lease(client, member_id: str, start: str, end: str, billing_day: int = 5, unit_count: int = 1) -> dict:
    r = client.post(
        "/leases",
        json={"member_id": member_id, "unit_count": unit_count, "start_date": start, "end_date": end, "billing_day": billing_day},
    )
    assert r.status_code == 201, r.text
    return r.json()


def issue(client, lease_id: str, start: str, end: str, expect: int | tuple[int, ...] = 201) -> dict:
    r = client.post(f"/leases/{lease_id}/invoices", params={"period_start": start, "period_end": end})
    allowed = (expect,) if isinstance(expect, int) else expect
    assert r.status_code in allowed, r.text
    return r.json()


def pay(client, invoice_id: str) -> dict:
    r = client.post(f"/invoices/{invoice_id}/pay")
    assert r.status_code == 200, r.text
    return r.json()