"""Online SQLite -> PostgreSQL migration tooling for Huey's SQL storage."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import tempfile
import threading
from datetime import datetime, timezone
from pathlib import Path

try:
    import psycopg
except ImportError:  # pragma: no cover
    psycopg = None

from huey.constants import EmptyData
from huey.exceptions import ConfigurationError
from huey.storage import BaseStorage, PostgresStorage, SqliteStorage

ALLOWED_STATES = {
    ("sqlite", "sqlite"),
    ("sqlite", "dual"),
    ("postgres", "dual"),
    ("postgres", "postgres"),
}
READ_BACKENDS = ("sqlite", "postgres")
WRITE_BACKENDS = ("sqlite", "dual", "postgres")
DEFAULT_STATE = {"read_backend": "sqlite", "write_backend": "sqlite"}
TABLES = ("task", "schedule", "kv", "counter")


def default_sqlite_path() -> str:
    return os.environ.get("HUEY_SQLITE_PATH") or os.path.join("data", "huey.sqlite")


def default_pg_dsn() -> str | None:
    return os.environ.get("HUEY_PG_DSN")


def default_state_path(sqlite_path: str | None = None) -> str:
    raw = os.environ.get("HUEY_STATE_FILE")
    if raw:
        return raw
    base = sqlite_path or default_sqlite_path()
    return os.path.join(os.path.dirname(os.path.abspath(base)), "huey_migration_state.json")


def default_report_path(sqlite_path: str | None = None) -> str:
    raw = os.environ.get("HUEY_BACKFILL_REPORT")
    if raw:
        return raw
    base = sqlite_path or default_sqlite_path()
    return os.path.join(os.path.dirname(os.path.abspath(base)), "huey_backfill_report.json")


def validate_state(state: dict) -> dict:
    read = state.get("read_backend")
    write = state.get("write_backend")
    if read not in READ_BACKENDS or write not in WRITE_BACKENDS:
        raise ValueError("invalid backend state: %r" % (state,))
    if (read, write) not in ALLOWED_STATES:
        raise ValueError("unsupported backend combination read=%s write=%s" % (read, write))
    return {"read_backend": read, "write_backend": write}


def load_state(path: str | None = None) -> dict:
    p = Path(path or default_state_path())
    if not p.exists():
        return dict(DEFAULT_STATE)
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ConfigurationError("state file %s is not valid JSON: %s" % (p, exc))
    if not isinstance(raw, dict):
        raise ConfigurationError("state file %s must contain a JSON object" % p)
    try:
        return validate_state(raw)
    except ValueError as exc:
        raise ConfigurationError(str(exc))


def write_state(state: dict, path: str | None = None) -> dict:
    clean = validate_state(state)
    p = Path(path or default_state_path())
    p.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix="huey_state.", suffix=".tmp", dir=str(p.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(clean, fh, sort_keys=True)
            fh.write("\n")
        os.replace(tmp, str(p))
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)
    return clean


class MigratingStorage(BaseStorage):
    """Huey storage that follows a persisted sqlite/dual/postgres state."""

    priority = True

    def __init__(self, name="huey", sqlite_path=None, pg_dsn=None, state_path=None,
                 table_prefix="huey", blocking=True, read_timeout=1, **pg_kwargs):
        super(MigratingStorage, self).__init__(name)
        self.sqlite_path = sqlite_path or default_sqlite_path()
        self.pg_dsn = pg_dsn or default_pg_dsn()
        self.state_file = str(state_path or default_state_path(self.sqlite_path))
        self.table_prefix = table_prefix
        self.blocking = blocking
        self.read_timeout = read_timeout
        self._pg_kwargs = pg_kwargs
        self._lock = threading.RLock()
        self._sqlite = None
        self._pg = None
        self._synced = set()

    def _sqlite_store(self):
        if self._sqlite is None:
            self._sqlite = SqliteStorage(name=self.name, filename=self.sqlite_path)
        return self._sqlite

    def _pg_store(self):
        if not self.pg_dsn:
            raise ConfigurationError("PostgreSQL DSN is not configured (HUEY_PG_DSN / pg_dsn)")
        if self._pg is None:
            self._pg = PostgresStorage(
                name=self.name, dsn=self.pg_dsn, blocking=self.blocking,
                read_timeout=self.read_timeout, table_prefix=self.table_prefix,
                **self._pg_kwargs
            )
        return self._pg

    def _read_store(self):
        read = load_state(self.state_file)["read_backend"]
        return self._sqlite_store() if read == "sqlite" else self._pg_store()

    def _write_store(self):
        write = load_state(self.state_file)["write_backend"]
        if write == "sqlite":
            return self._sqlite_store()
        if write == "postgres":
            return self._pg_store()
        return None  # dual

    def _is_dual(self):
        return load_state(self.state_file)["write_backend"] == "dual"

    def _sync_baseline(self, *tables):
        """Before mutating legacy rows in dual mode, copy the SQLite baseline for
        the touched tables into PostgreSQL so both sides start identical."""
        if not self._is_dual():
            return
        todo = [t for t in tables if t not in self._synced]
        if not todo:
            return
        import re as _re
        import sqlite3
        with self._lock:
            todo = [t for t in todo if t not in self._synced]
            if not todo:
                return
            pg = self._pg_store()
            sqlite = self._sqlite_store()
            prefix = _re.sub("[^A-Za-z0-9_]", "", self.table_prefix)
            conn = sqlite3.connect("file:%s?mode=ro" % self.sqlite_path, uri=True)
            try:
                selects = {
                    "task": "select id, queue, data, priority from task order by id",
                    "schedule": "select id, queue, data, timestamp from schedule order by id",
                    "kv": "select queue, key, value from kv order by queue, key",
                    "counter": "select queue, key, value from counter order by queue, key",
                }
                cols = {
                    "task": ["id", "queue", "data", "priority"],
                    "schedule": ["id", "queue", "data", "timestamp"],
                    "kv": ["queue", "key", "value"],
                    "counter": ["queue", "key", "value"],
                }
                conflicts = {"task": "(id)", "schedule": "(id)", "kv": "(queue, key)", "counter": "(queue, key)"}
                with psycopg.connect(self.pg_dsn, autocommit=False) as pconn:
                    with pconn.cursor() as cur:
                        for table in todo:
                            rows = [tuple(r) for r in conn.execute(selects[table]).fetchall()]
                            if table in ("task", "schedule"):
                                rows = [(r[0], _text(r[1]), r[2], r[3]) for r in rows]
                            else:
                                rows = [(_text(r[0]), _text(r[1]), r[2]) for r in rows]
                            tname = "%s_%s" % (prefix, table)
                            collist = cols[table]
                            for start in range(0, len(rows), 400):
                                chunk = rows[start:start + 400]
                                values_sql = ", ".join("(%s)" % ", ".join(["%s"] * len(collist)) for _ in chunk)
                                params = []
                                for r in chunk:
                                    params.extend(list(r))
                                if table == "counter":
                                    sql = ("insert into %s as c (%s) values %s on conflict %s do update set "
                                           "value = greatest(c.value, excluded.value) where c.value < excluded.value") % (
                                        tname, ", ".join(collist), values_sql, conflicts[table])
                                else:
                                    sql = "insert into %s (%s) values %s on conflict %s do nothing" % (
                                        tname, ", ".join(collist), values_sql, conflicts[table])
                                cur.execute(sql, params)
                            if table in ("task", "schedule"):
                                seq = tname + "_id_seq"
                                cur.execute("select coalesce(max(id), 0) from %s" % tname)
                                _set_sequence(cur, seq, int(cur.fetchone()[0]))
                    pconn.commit()
            finally:
                conn.close()
            self._synced.update(todo)

    def _both(self, method, *args, **kwargs):
        if method in ("dequeue",):
            self._sync_baseline("task")
        elif method in ("read_schedule",):
            self._sync_baseline("schedule")
        elif method in ("pop_data", "put_if_empty", "delete_data"):
            self._sync_baseline("kv")
        elif method in ("incr", "delete_counter"):
            self._sync_baseline("counter")
        with self._lock:
            left = getattr(self._sqlite_store(), method)(*args, **kwargs)
            right = getattr(self._pg_store(), method)(*args, **kwargs)
            return left, right
    def close(self):
        with self._lock:
            result = None
            if self._sqlite is not None:
                result = self._sqlite.close()
                self._sqlite = None
            if self._pg is not None:
                result = self._pg.close() or result
                self._pg = None
            return result

    def _static(self, method):
        store = self._read_store()
        return getattr(store, method)()

    def _mut(self, method, *args, **kwargs):
        store = self._write_store()
        if store is not None:
            return getattr(store, method)(*args, **kwargs)
        left, right = self._both(method, *args, **kwargs)
        return left

    def _mut_match(self, method, *args, **kwargs):
        store = self._write_store()
        if store is not None:
            return getattr(store, method)(*args, **kwargs)
        left, right = self._both(method, *args, **kwargs)
        if left != right:
            raise ConfigurationError(
                "dual-write divergence in %s: sqlite=%r postgres=%r" % (method, left, right))
        return left

    def enqueue(self, data, priority=None):
        return self._mut("enqueue", data, priority=priority)

    def dequeue(self):
        return self._mut_match("dequeue")

    def queue_size(self):
        return self._static("queue_size")

    def enqueued_items(self, limit=None):
        return self._read_store().enqueued_items(limit=limit)

    def flush_queue(self):
        return self._mut("flush_queue")

    def add_to_schedule(self, data, ts):
        return self._mut("add_to_schedule", data, ts)

    def read_schedule(self, ts):
        store = self._write_store()
        if store is not None:
            return store.read_schedule(ts)
        return self._mut_match("read_schedule", ts)

    def schedule_size(self):
        return self._static("schedule_size")

    def scheduled_items(self, limit=None):
        return self._read_store().scheduled_items(limit=limit)

    def flush_schedule(self):
        return self._mut("flush_schedule")

    def put_data(self, key, value, is_result=False):
        return self._mut("put_data", key, value, is_result=is_result)

    def peek_data(self, key):
        return self._read_store().peek_data(key)

    def pop_data(self, key):
        return self._mut_match("pop_data", key)

    def delete_data(self, key):
        return self._mut("delete_data", key)

    def has_data_for_key(self, key):
        return self._read_store().has_data_for_key(key)

    def put_if_empty(self, key, value, ttl=None):
        return self._mut_match("put_if_empty", key, value)

    def incr(self, key, amount=1):
        return self._mut_match("incr", key, amount=amount)

    def delete_counter(self, key):
        return self._mut("delete_counter", key)

    def result_store_size(self):
        return self._static("result_store_size")

    def result_items(self):
        return self._read_store().result_items()

    def flush_results(self):
        return self._mut("flush_results")

    def flush_counters(self):
        return self._mut("flush_counters")

    def flush_all(self):
        return self._mut("flush_all")


def open_storage(name="huey", sqlite_path=None, pg_dsn=None, state_path=None,
                 table_prefix="huey", blocking=True, read_timeout=1, **pg_kwargs):
    """Return a live-migrating Huey storage honoring the persisted state file."""
    return MigratingStorage(
        name=name, sqlite_path=sqlite_path, pg_dsn=pg_dsn, state_path=state_path,
        table_prefix=table_prefix, blocking=blocking, read_timeout=read_timeout,
        **pg_kwargs
    )


def _hex(value):
    if value is None:
        return None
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


def canonical_row(table, row):
    if table == "task":
        return {"id": int(row[0]), "queue": _text(row[1]), "data": _hex(row[2]), "priority": float(row[3])}
    if table == "schedule":
        return {"id": int(row[0]), "queue": _text(row[1]), "data": _hex(row[2]), "timestamp": float(row[3])}
    if table == "kv":
        return {"queue": _text(row[0]), "key": _text(row[1]), "value": _hex(row[2])}
    if table == "counter":
        return {"queue": _text(row[0]), "key": _text(row[1]), "value": int(row[2])}
    raise KeyError(table)


def table_digest(table, rows):
    key = (lambda r: r[0]) if table in ("task", "schedule") else (lambda r: (r[0], r[1]))
    lines = [
        json.dumps(canonical_row(table, r), sort_keys=True, separators=(",", ":"), ensure_ascii=False)
        for r in sorted(rows, key=key)
    ]
    body = "\n".join(lines) + ("\n" if lines else "")
    return {"count": len(lines), "sha256": hashlib.sha256(body.encode("utf-8")).hexdigest()}


SQLITE_SELECTS = {
    "task": "select id, queue, data, priority from task order by id",
    "schedule": "select id, queue, data, timestamp from schedule order by id",
    "kv": "select queue, key, value from kv order by queue, key",
    "counter": "select queue, key, value from counter order by queue, key",
}


def _pg_table(prefix, table):
    return "%s_%s" % (prefix, table)


def _redact_dsn(dsn):
    try:
        return psycopg.conninfo.conninfo_to_dict(dsn)
    except Exception:
        return None


def _set_sequence(cur, seq, target_value):
    cur.execute("select last_value, is_called from %s" % seq)
    last_value, is_called = cur.fetchone()
    current = int(last_value) if is_called else int(last_value) - 1
    if target_value > current:
        if target_value == 0:
            cur.execute("select setval(%s, 1, false)", (seq,))
        else:
            cur.execute("select setval(%s, %s, true)", (seq, target_value))


def prepare(sqlite_path, pg_dsn, table_prefix="huey"):
    """Create the target schema and pre-seed id sequences for zero-downtime dual-write."""
    if psycopg is None:
        raise ConfigurationError("psycopg 3.2 or newer is required")
    import sqlite3
    if not os.path.exists(sqlite_path):
        raise FileNotFoundError(sqlite_path)
    simport = __import__("re").sub("[^A-Za-z0-9_]", "", table_prefix)
    if not simport:
        raise ValueError("table_prefix yields an empty identifier")
    boot = PostgresStorage(name="__prepare__", dsn=pg_dsn, table_prefix=table_prefix, blocking=False)
    boot.close()
    conn = sqlite3.connect("file:%s?mode=ro" % sqlite_path, uri=True)
    try:
        maxima = {
            "task": int(conn.execute("select coalesce(max(id), 0) from task").fetchone()[0]),
            "schedule": int(conn.execute("select coalesce(max(id), 0) from schedule").fetchone()[0]),
        }
    finally:
        conn.close()
    with psycopg.connect(pg_dsn, autocommit=False) as pconn:
        with pconn.cursor() as cur:
            for table in ("task", "schedule"):
                _set_sequence(cur, _pg_table(simport, table) + "_id_seq", maxima[table])
        pconn.commit()
    return {"status": "ok", "table_prefix": simport, "sequences": maxima}


def backfill(sqlite_path, pg_dsn, table_prefix="huey", report_path=None):
    if psycopg is None:
        raise ConfigurationError("psycopg 3.2 or newer is required")
    import sqlite3
    if not os.path.exists(sqlite_path):
        raise FileNotFoundError(sqlite_path)
    simport = __import__("re").sub("[^A-Za-z0-9_]", "", table_prefix)
    if not simport:
        raise ValueError("table_prefix yields an empty identifier")
    # Create the target schema with the real storage DDL.
    boot = PostgresStorage(name="__backfill__", dsn=pg_dsn, table_prefix=table_prefix,
                           blocking=False)
    boot.close()
    sqlite_rows = {}
    conn = sqlite3.connect("file:%s?mode=ro" % sqlite_path, uri=True)
    try:
        for table in TABLES:
            raw = [tuple(r) for r in conn.execute(SQLITE_SELECTS[table]).fetchall()]
            if table in ("task", "schedule"):
                raw = [(r[0], _text(r[1]), r[2], r[3]) for r in raw]
            else:
                raw = [(_text(r[0]), _text(r[1]), r[2]) for r in raw]
            sqlite_rows[table] = raw
    finally:
        conn.close()

    inserted = {t: 0 for t in TABLES}
    with psycopg.connect(pg_dsn, autocommit=False) as conn:
        with conn.cursor() as cur:
            cols = {
                "task": ["id", "queue", "data", "priority"],
                "schedule": ["id", "queue", "data", "timestamp"],
                "kv": ["queue", "key", "value"],
                "counter": ["queue", "key", "value"],
            }
            conflicts = {
                "task": "(id)",
                "schedule": "(id)",
                "kv": "(queue, key)",
                "counter": "(queue, key)",
            }
            on_conflict = {
                "task": "do nothing",
                "schedule": "do nothing",
                "kv": "do nothing",
                "counter": "do update set value = greatest(c.value, excluded.value) where c.value < excluded.value",
            }
            for table in TABLES:
                rows = sqlite_rows[table]
                tname = _pg_table(simport, table)
                collist = cols[table]
                for start in range(0, len(rows), 400):
                    chunk = rows[start:start + 400]
                    values_sql = ", ".join(
                        "(%s)" % ", ".join(["%s"] * len(collist)) for _ in chunk
                    )
                    params = []
                    for r in chunk:
                        params.extend(list(r))
                    alias = " as c" if table == "counter" else ""
                    sql = "insert into %s%s (%s) values %s on conflict %s %s" % (
                        tname, alias, ", ".join(collist), values_sql, conflicts[table], on_conflict[table],
                    )
                    cur.execute(sql, params)
                    inserted[table] += cur.rowcount if cur.rowcount > 0 else 0
            for table in ("task", "schedule"):
                seq = _pg_table(simport, table) + "_id_seq"
                cur.execute("select coalesce(max(id), 0) from %s" % _pg_table(simport, table))
                max_id = int(cur.fetchone()[0])
                _set_sequence(cur, seq, max_id)
        conn.commit()

    with psycopg.connect(pg_dsn, autocommit=True) as conn:
        target_rows = {}
        with conn.cursor() as cur:
            for table in TABLES:
                cur.execute("select %s from %s order by %s" % (
                    ", ".join(cols[table]), _pg_table(simport, table),
                    "id" if table in ("task", "schedule") else "queue, key",
                ))
                target_rows[table] = cur.fetchall()
    report_tables = {}
    ok = True
    for table in TABLES:
        src_rows = sqlite_rows[table]
        tgt_all = target_rows[table]
        src = table_digest(table, src_rows)
        if table in ("task", "schedule"):
            tgt_map = {r[0]: r for r in tgt_all}
            src_keys = {r[0] for r in src_rows}
            projection = []
            matched = 0
            for r in src_rows:
                t = tgt_map.get(r[0])
                if t is not None and canonical_row(table, t) == canonical_row(table, r):
                    projection.append(t)
                    matched += 1
            extra = sum(1 for t in tgt_all if t[0] not in src_keys)
        else:
            tgt_map = {(r[0], r[1]): r for r in tgt_all}
            src_keys = {(r[0], r[1]) for r in src_rows}
            projection = []
            matched = 0
            for r in src_rows:
                t = tgt_map.get((r[0], r[1]))
                if t is None:
                    continue
                if table == "kv" and canonical_row(table, t) == canonical_row(table, r):
                    projection.append(t)
                    matched += 1
                elif table == "counter" and int(t[2]) >= int(r[2]):
                    projection.append((r[0], r[1], int(r[2])))  # source-visible projection
                    matched += 1
            extra = sum(1 for t in tgt_all if (t[0], t[1]) not in src_keys)
        tgt_projection = table_digest(table, projection)
        good = (matched == src["count"]) and (src["sha256"] == tgt_projection["sha256"])
        ok = ok and good
        report_tables[table] = {
            "source_count": src["count"],
            "target_count": len(tgt_all),
            "matched_source_count": matched,
            "extra_target_count": extra,
            "source_sha256": src["sha256"],
            "target_sha256": tgt_projection["sha256"],
            "inserted_this_run": inserted[table],
            "ok": good,
        }
    report = {
        "status": "ok" if ok else "mismatch",
        "sqlite": os.path.abspath(sqlite_path),
        "table_prefix": simport,
        "tables": report_tables,
    }
    if report_path:
        rp = Path(report_path)
        rp.parent.mkdir(parents=True, exist_ok=True)
        rp.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return report


def _parser():
    parser = argparse.ArgumentParser(prog="python -m huey.migration")
    sub = parser.add_subparsers(dest="command")
    b = sub.add_parser("backfill", help="idempotently copy a SQLite Huey DB into PostgreSQL")
    b.add_argument("--sqlite", default=None)
    b.add_argument("--pg-dsn", default=None)
    b.add_argument("--table-prefix", default=None)
    b.add_argument("--report", default=None)
    p = sub.add_parser("prepare", help="create target tables and pre-seed id sequences before dual-write")
    p.add_argument("--sqlite", default=None)
    p.add_argument("--pg-dsn", default=None)
    p.add_argument("--table-prefix", default=None)
    c = sub.add_parser("cutover", help="change the persisted read/write backend state")
    c.add_argument("--read", required=True, choices=READ_BACKENDS)
    c.add_argument("--write", required=True, choices=WRITE_BACKENDS)
    c.add_argument("--state", default=None)
    c.add_argument("--pg-dsn", default=None)
    s = sub.add_parser("status", help="print the persisted backend state")
    s.add_argument("--state", default=None)
    return parser


def main(argv=None):
    parser = _parser()
    args = parser.parse_args(argv)
    if args.command == "cutover":
        if args.pg_dsn:
            os.environ["HUEY_PG_DSN"] = args.pg_dsn
        try:
            state = validate_state({"read_backend": args.read, "write_backend": args.write})
        except ValueError as exc:
            print(str(exc), file=sys.stderr)
            return 2
        needs_pg = state["read_backend"] == "postgres" or state["write_backend"] in ("postgres", "dual")
        if needs_pg and not default_pg_dsn():
            print("HUEY_PG_DSN (or --pg-dsn) is required for postgres or dual-write modes", file=sys.stderr)
            return 2
        saved = write_state(state, args.state or default_state_path())
        print(json.dumps({"state_file": str(args.state or default_state_path()), "state": saved}, sort_keys=True))
        return 0
    if args.command == "status":
        state = load_state(args.state or default_state_path())
        print(json.dumps(state, sort_keys=True))
        return 0
    if args.command == "prepare":
        sqlite_path = args.sqlite or default_sqlite_path()
        pg_dsn = args.pg_dsn or default_pg_dsn()
        prefix = args.table_prefix or os.environ.get("HUEY_TABLE_PREFIX") or "huey"
        if not pg_dsn:
            print("HUEY_PG_DSN (or --pg-dsn) is required", file=sys.stderr)
            return 2
        try:
            summary = prepare(sqlite_path, pg_dsn, table_prefix=prefix)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            print("prepare failed: %s: %s" % (type(exc).__name__, exc), file=sys.stderr)
            return 2
        print(json.dumps(summary, sort_keys=True))
        return 0
    if args.command == "backfill":
        sqlite_path = args.sqlite or default_sqlite_path()
        pg_dsn = args.pg_dsn or default_pg_dsn()
        prefix = args.table_prefix or os.environ.get("HUEY_TABLE_PREFIX") or "huey"
        report_path = args.report or default_report_path(sqlite_path)
        if not pg_dsn:
            print("HUEY_PG_DSN (or --pg-dsn) is required", file=sys.stderr)
            return 2
        try:
            report = backfill(sqlite_path, pg_dsn, table_prefix=prefix, report_path=report_path)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            print("backfill failed: %s: %s" % (type(exc).__name__, exc), file=sys.stderr)
            return 2
        summary = {"status": report["status"], "report": report_path,
                   "tables": {t: {"count": v["target_count"], "ok": v["ok"]}
                              for t, v in report["tables"].items()}}
        print(json.dumps(summary, sort_keys=True))
        return 0 if report["status"] == "ok" else 1
    parser.print_help()
    return 2


if __name__ == "__main__":
    raise SystemExit(main())