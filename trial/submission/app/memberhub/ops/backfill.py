"""Idempotent SQLite -> PostgreSQL backfill with row-by-row verification.

Usage: python -m memberhub.ops.backfill [--source PATH] [--target URL] [--report PATH]

Copies all six tables preserving ids/values (typed storage conversion only),
leaves rows that already exist untouched, merges counters with GREATEST, then
compares source/target counts and SHA-256 row digests and writes a JSON report.
Exit codes: 0 match, 1 mismatch (report still written), 2 config/db error.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sqlite3
import sys
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any

from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import SQLAlchemyError

from ..config import (
    backfill_report_path,
    normalize_pg_url,
    pg_url,
    source_db_path,
)
from ..v2_store import (
    DATE_COLUMNS,
    HEAD_REVISION,
    TABLE_COLUMNS,
    TABLE_NAMES,
    TIMESTAMP_COLUMNS,
)

TS_FORMAT = "%Y-%m-%dT%H:%M:%SZ"

INSERT_SQL = {
    "members": (
        "INSERT INTO members (id, name, tier, status, seat_limit, created_at, updated_at, deleted_at) "
        "VALUES (:id, :name, :tier, :status, :seat_limit, :created_at, :updated_at, :deleted_at) "
        "ON CONFLICT DO NOTHING"
    ),
    "leases": (
        "INSERT INTO leases (id, member_id, unit_count, start_date, end_date, billing_day, "
        "daily_rate_cents, status, created_at, updated_at) "
        "VALUES (:id, :member_id, :unit_count, :start_date, :end_date, :billing_day, "
        ":daily_rate_cents, :status, :created_at, :updated_at) ON CONFLICT DO NOTHING"
    ),
    "invoices": (
        "INSERT INTO invoices (id, invoice_no, lease_id, member_id, period_start, period_end, "
        "days, subtotal_cents, discount_cents, amount_cents, status, issued_at, due_date, "
        "paid_at, created_at, updated_at, deleted_at) "
        "VALUES (:id, :invoice_no, :lease_id, :member_id, :period_start, :period_end, "
        ":days, :subtotal_cents, :discount_cents, :amount_cents, :status, :issued_at, :due_date, "
        ":paid_at, :created_at, :updated_at, :deleted_at) ON CONFLICT DO NOTHING"
    ),
    "audit_events": (
        "INSERT INTO audit_events (id, entity_type, entity_id, action, actor, payload, created_at) "
        "VALUES (:id, :entity_type, :entity_id, :action, :actor, :payload, :created_at) "
        "ON CONFLICT DO NOTHING"
    ),
    "outbox_events": (
        "INSERT INTO outbox_events (id, dedupe_key, topic, aggregate_type, aggregate_id, payload, "
        "created_at, published_at) "
        "VALUES (:id, :dedupe_key, :topic, :aggregate_type, :aggregate_id, :payload, "
        ":created_at, :published_at) ON CONFLICT DO NOTHING"
    ),
    "counters": (
        "INSERT INTO counters (name, value) VALUES (:name, :value) "
        "ON CONFLICT (name) DO UPDATE SET value = GREATEST(counters.value, EXCLUDED.value)"
    ),
}


class BackfillError(Exception):
    pass


def _ts_digest(value: Any) -> Any:
    if value is None:
        return None
    if isinstance(value, datetime):
        dt = value
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc).strftime(TS_FORMAT)
    raw = str(value).strip()
    dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).strftime(TS_FORMAT)


def _date_digest(value: Any) -> Any:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.date().isoformat()
    if isinstance(value, date):
        return value.isoformat()
    return date.fromisoformat(str(value)).isoformat()


def canonical_line(table: str, row: dict) -> str:
    obj: dict[str, Any] = {}
    for column in TABLE_COLUMNS[table]:
        value = row[column]
        if column in TIMESTAMP_COLUMNS.get(table, ()):
            value = _ts_digest(value)
        elif column in DATE_COLUMNS.get(table, ()):
            value = _date_digest(value)
        elif isinstance(value, bool):
            value = int(value)
        obj[column] = value
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def row_digest(table: str, rows: list[dict]) -> str:
    key = "name" if table == "counters" else "id"
    lines = [canonical_line(table, row) for row in sorted(rows, key=lambda r: r[key])]
    payload = "\n".join(lines)
    if payload:
        payload += "\n"
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _to_pg_row(table: str, row: dict) -> dict:
    out: dict[str, Any] = {}
    for column in TABLE_COLUMNS[table]:
        value = row[column]
        if value is None:
            out[column] = None
        elif column in TIMESTAMP_COLUMNS.get(table, ()):
            out[column] = _ts_digest(value)
            out[column] = datetime.strptime(out[column], TS_FORMAT).replace(
                tzinfo=timezone.utc
            )
        elif column in DATE_COLUMNS.get(table, ()):
            out[column] = date.fromisoformat(_date_digest(value))
        else:
            out[column] = value
    return out


def _strip_sqlite_url(value: str) -> str:
    if value.startswith("sqlite:///"):
        return value[len("sqlite:///"):]
    return value


def read_source(path: Path) -> dict[str, list[dict]]:
    if not path.is_file():
        raise BackfillError(f"source database not found: {path}")
    try:
        conn = sqlite3.connect(str(path))
    except sqlite3.Error as exc:
        raise BackfillError(f"cannot open source database: {exc}") from exc
    try:
        conn.row_factory = sqlite3.Row
        existing = {
            row[0]
            for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
        }
        missing = [table for table in TABLE_NAMES if table not in existing]
        if missing:
            raise BackfillError("source is missing tables: " + ", ".join(missing))
        tables: dict[str, list[dict]] = {}
        for table in TABLE_NAMES:
            columns = TABLE_COLUMNS[table]
            column_sql = ", ".join('"' + column + '"' for column in columns)
            try:
                rows = [
                    dict(row)
                    for row in conn.execute(
                        f'SELECT {column_sql} FROM "{table}" ORDER BY 1'
                    )
                ]
            except sqlite3.Error as exc:
                raise BackfillError(f"cannot read source table {table}: {exc}") from exc
            tables[table] = rows
        return tables
    finally:
        conn.close()


def _read_target(engine) -> dict[str, list[dict]]:
    tables: dict[str, list[dict]] = {}
    with engine.connect() as conn:
        for table in TABLE_NAMES:
            columns = ", ".join(TABLE_COLUMNS[table])
            rows = [
                dict(row._mapping)
                for row in conn.execute(text(f"SELECT {columns} FROM {table} ORDER BY 1"))
            ]
            tables[table] = rows
    return tables


def _counts(conn) -> dict[str, int]:
    out: dict[str, int] = {}
    for table in TABLE_NAMES:
        out[table] = int(conn.execute(text(f"SELECT count(*) FROM {table}")).scalar_one())
    return out


def _check_schema_head(engine) -> None:
    try:
        with engine.connect() as conn:
            versions = list(
                conn.execute(text("SELECT version_num FROM alembic_version")).scalars()
            )
            if versions != [HEAD_REVISION]:
                raise BackfillError(
                    f"target schema is not at head {HEAD_REVISION}: {versions!r}"
                )
            for table in TABLE_NAMES:
                exists = conn.execute(
                    text("SELECT to_regclass(:name)"), {"name": table}
                ).scalar()
                if exists is None:
                    raise BackfillError(f"target schema is missing table {table}")
    except BackfillError:
        raise
    except SQLAlchemyError as exc:
        raise BackfillError(f"cannot inspect target schema: {exc}") from exc


def redact_target(url: str) -> str:
    try:
        return make_url(url).render_as_string(hide_password=True)
    except Exception:
        return "postgresql://***"


def _write_json(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    tmp.replace(path)


def run(source_arg: str | None, target_arg: str | None, report_arg: str | None) -> int:
    source = Path(_strip_sqlite_url(source_arg)) if source_arg else source_db_path()
    target_raw = target_arg if target_arg else pg_url()
    if not target_raw:
        raise BackfillError("no target: pass --target or set MEMBERHUB_PG_URL")
    report_path = Path(report_arg) if report_arg else backfill_report_path()

    source_tables = read_source(source)
    try:
        normalized_target = normalize_pg_url(target_raw)
        target_display = redact_target(normalized_target)
        engine = create_engine(
            normalized_target,
            future=True,
            pool_pre_ping=True,
            connect_args={"connect_timeout": 10},
        )
    except Exception as exc:
        raise BackfillError(f"invalid target database URL: {exc}") from exc

    try:
        _check_schema_head(engine)
        with engine.begin() as conn:
            before = _counts(conn)
            for table in TABLE_NAMES:
                rows = [_to_pg_row(table, row) for row in source_tables[table]]
                if rows:
                    conn.execute(text(INSERT_SQL[table]), rows)
            after = _counts(conn)
        inserted = {table: after[table] - before[table] for table in TABLE_NAMES}

        target_tables = _read_target(engine)
    except BackfillError:
        raise
    except SQLAlchemyError as exc:
        raise BackfillError(f"target database error: {exc}") from exc
    finally:
        engine.dispose()

    report_tables: dict[str, dict] = {}
    all_ok = True
    for table in TABLE_NAMES:
        source_rows = source_tables[table]
        target_rows = target_tables[table]
        source_digest = row_digest(table, source_rows)
        target_digest = row_digest(table, target_rows)
        ok = (
            len(source_rows) == len(target_rows)
            and source_digest == target_digest
        )
        all_ok = all_ok and ok
        report_tables[table] = {
            "source_count": len(source_rows),
            "target_count": len(target_rows),
            "source_sha256": source_digest,
            "target_sha256": target_digest,
            "inserted_this_run": inserted[table],
            "ok": ok,
        }

    status = "ok" if all_ok else "mismatch"
    report = {
        "status": status,
        "source": str(source),
        "target": target_display,
        "tables": report_tables,
    }
    try:
        _write_json(report_path, report)
    except OSError as exc:
        raise BackfillError(f"cannot write report: {exc}") from exc

    summary = {
        "status": status,
        "report": str(report_path),
        "tables": {
            table: {
                "inserted_this_run": info["inserted_this_run"],
                "ok": info["ok"],
            }
            for table, info in report_tables.items()
        },
    }
    print(json.dumps(summary, ensure_ascii=False, separators=(",", ":")))
    return 0 if all_ok else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m memberhub.ops.backfill")
    parser.add_argument("--source", default=None)
    parser.add_argument("--target", default=None)
    parser.add_argument("--report", default=None)
    args = parser.parse_args(argv)
    try:
        return run(args.source, args.target, args.report)
    except BackfillError as exc:
        print(
            json.dumps({"status": "error", "error": str(exc)}, ensure_ascii=False),
            file=sys.stderr,
        )
        return 2
    except Exception as exc:  # defensive: any unexpected failure is a config/db error
        print(
            json.dumps({"status": "error", "error": f"{type(exc).__name__}: {exc}"}),
            file=sys.stderr,
        )
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
