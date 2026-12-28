"""Idempotent, verified SQLite v1 -> PostgreSQL v2 backfill."""
from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
from pathlib import Path

import sqlalchemy as sa
from sqlalchemy import create_engine, text
from sqlalchemy.dialects.postgresql import insert as pg_insert

from ..config import APP_ROOT, DATA_DIR
from ..v2_models import TABLES, counters
from .common import TABLE_COLUMNS, TABLE_ORDER, canonical_row, table_digest, to_db_row


def default_source() -> str:
    return os.environ.get("MEMBERHUB_SOURCE_DB") or str(DATA_DIR / "memberhub.db")


def default_report() -> str:
    return os.environ.get("MEMBERHUB_BACKFILL_REPORT") or str(DATA_DIR / "backfill_report.json")


def source_tables(source: str) -> dict[str, list[dict]]:
    conn = sqlite3.connect(f"file:{source}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    out: dict[str, list[dict]] = {}
    try:
        for table in TABLE_ORDER:
            cols = ", ".join(TABLE_COLUMNS[table])
            order = "name" if table == "counters" else "id"
            rows = conn.execute(f"SELECT {cols} FROM {table} ORDER BY {order}").fetchall()
            out[table] = [canonical_row(table, dict(r)) for r in rows]
    finally:
        conn.close()
    return out


def target_tables(engine: sa.Engine) -> dict[str, list[dict]]:
    out: dict[str, list[dict]] = {}
    with engine.connect() as conn:
        conn.execute(text("SET TIME ZONE 'UTC'"))
        for table in TABLE_ORDER:
            cols = ", ".join(TABLE_COLUMNS[table])
            order = "name" if table == "counters" else "id"
            rows = conn.execute(text(f"SELECT {cols} FROM {table} ORDER BY {order}")).all()
            out[table] = [canonical_row(table, dict(r._mapping)) for r in rows]
    return out


def copy_rows(engine: sa.Engine, source: dict[str, list[dict]]) -> dict[str, int]:
    inserted: dict[str, int] = {}
    with engine.begin() as conn:
        for table_name in TABLE_ORDER:
            table = TABLES[table_name]
            key = "name" if table_name == "counters" else "id"
            rows = source[table_name]
            before = conn.execute(text(f"SELECT count(*) FROM {table_name}")).scalar_one()
            for start in range(0, len(rows), 500):
                chunk = rows[start:start + 500]
                values = [to_db_row(table, r) for r in chunk]
                stmt = pg_insert(table).values(values)
                if table_name == "counters":
                    stmt = stmt.on_conflict_do_update(
                        index_elements=[key],
                        set_={"value": sa.func.greatest(counters.c.value, stmt.excluded.value)},
                    )
                else:
                    stmt = stmt.on_conflict_do_nothing(index_elements=[key])
                conn.execute(stmt)
            after = conn.execute(text(f"SELECT count(*) FROM {table_name}")).scalar_one()
            inserted[table_name] = after - before
    return inserted


def run(source: str, target_url: str, report_path: str) -> dict:
    engine = create_engine(target_url, pool_pre_ping=True, future=True)
    try:
        source_rows = source_tables(source)
        inserted = copy_rows(engine, source_rows)
        target_rows = target_tables(engine)
    finally:
        engine.dispose()

    tables: dict[str, dict] = {}
    ok = True
    for table in TABLE_ORDER:
        src = table_digest(table, source_rows[table])
        tgt = table_digest(table, target_rows[table])
        good = src == tgt
        ok = ok and good
        tables[table] = {
            "source_count": src["count"],
            "target_count": tgt["count"],
            "source_sha256": src["sha256"],
            "target_sha256": tgt["sha256"],
            "inserted_this_run": inserted.get(table, 0),
            "ok": good,
        }
    report = {
        "status": "ok" if ok else "mismatch",
        "source": source,
        "target": sa.engine.url.make_url(target_url).render_as_string(hide_password=True),
        "tables": tables,
    }
    path = Path(report_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Backfill SQLite v1 data into PostgreSQL v2")
    parser.add_argument("--source", default=default_source())
    parser.add_argument("--target", default=os.environ.get("MEMBERHUB_PG_URL"))
    parser.add_argument("--report", default=default_report())
    args = parser.parse_args(argv)
    if not args.target:
        print("MEMBERHUB_PG_URL or --target is required", file=sys.stderr)
        return 2
    if not Path(args.source).exists():
        print(f"source sqlite database not found: {args.source}", file=sys.stderr)
        return 2
    try:
        report = run(args.source, args.target, args.report)
    except Exception as exc:  # noqa: BLE001 - CLI boundary
        print(f"backfill failed: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 2
    summary = {
        "status": report["status"],
        "report": args.report,
        "tables": {t: {"count": v["target_count"], "ok": v["ok"]} for t, v in report["tables"].items()},
    }
    print(json.dumps(summary, sort_keys=True))
    return 0 if report["status"] == "ok" else 1


if __name__ == "__main__":
    raise SystemExit(main())
