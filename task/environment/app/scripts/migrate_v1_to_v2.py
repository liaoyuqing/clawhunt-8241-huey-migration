"""LEGACY one-shot v1 -> v2 copy script (kept only as the migration starting point).

It assumes an empty, already-created PostgreSQL schema, inserts every row with
plain INSERT (no conflict handling), keeps no ledger and verifies nothing.
A second run fails on duplicate keys; it cannot be used during a live cutover.
"""
from __future__ import annotations

import argparse
import sqlite3
import sys

import psycopg
from sqlalchemy.engine import make_url

TABLES = [
    (
        "members",
        ["id", "name", "tier", "status", "seat_limit", "created_at", "updated_at", "deleted_at"],
        ["", "", "", "", "", "::timestamptz", "::timestamptz", "::timestamptz"],
    ),
    (
        "leases",
        [
            "id", "member_id", "unit_count", "start_date", "end_date",
            "billing_day", "daily_rate_cents", "status", "created_at", "updated_at",
        ],
        ["", "", "", "::date", "::date", "", "", "", "::timestamptz", "::timestamptz"],
    ),
    (
        "invoices",
        [
            "id", "invoice_no", "lease_id", "member_id", "period_start", "period_end",
            "days", "subtotal_cents", "discount_cents", "amount_cents", "status",
            "issued_at", "due_date", "paid_at", "created_at", "updated_at", "deleted_at",
        ],
        [
            "", "", "", "", "::date", "::date", "", "", "", "", "",
            "::timestamptz", "::date", "::timestamptz", "::timestamptz", "::timestamptz", "::timestamptz",
        ],
    ),
    (
        "audit_events",
        ["id", "entity_type", "entity_id", "action", "actor", "payload", "created_at"],
        ["", "", "", "", "", "::jsonb", "::timestamptz"],
    ),
    (
        "outbox_events",
        [
            "id", "dedupe_key", "topic", "aggregate_type", "aggregate_id",
            "payload", "created_at", "published_at",
        ],
        ["", "", "", "", "", "::jsonb", "::timestamptz", "::timestamptz"],
    ),
    ("counters", ["name", "value"], ["", ""]),
]


def conninfo(url: str) -> str:
    u = make_url(url)
    parts = [f"host={u.host}", f"port={u.port or 5432}", f"dbname={u.database}", f"user={u.username}"]
    if u.password:
        parts.append(f"password={u.password}")
    return " ".join(parts)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--sqlite", required=True)
    parser.add_argument("--pg-url", required=True)
    args = parser.parse_args()
    src = sqlite3.connect(args.sqlite)
    dst = psycopg.connect(conninfo(args.pg_url), autocommit=False)
    try:
        for table, cols, casts in TABLES:
            rows = src.execute(f"SELECT {', '.join(cols)} FROM {table} ORDER BY 1").fetchall()
            sql = "INSERT INTO " + table + " (" + ", ".join(cols) + ") VALUES (" + ", ".join("%s" + c for c in casts) + ")"
            with dst.cursor() as cur:
                cur.executemany(sql, rows)
            print(f"copied {len(rows)} rows into {table}")
        dst.commit()
    except Exception:
        dst.rollback()
        raise
    finally:
        dst.close()
        src.close()
    print("legacy one-shot copy finished; re-running this script will fail")
    return 0


if __name__ == "__main__":
    sys.exit(main())
