"""
Online SQLite -> PostgreSQL migration tooling for Huey.

This module provides:

* ``open_storage(...)`` / :class:`MigratingStorage` -- a live storage layer
  that routes reads and writes to SQLite and/or PostgreSQL according to an
  atomically-written state file, re-read on every operation.
* ``prepare`` / ``backfill`` -- copy a legacy SQLite queue into PostgreSQL
  while live dual-writes are still happening.
* ``cutover`` / ``status`` and the ``python -m huey.migration`` command line
  interface.
"""
import argparse
import hashlib
import json
import os
import sqlite3
import sys
import tempfile
import threading
import time

from huey.constants import EmptyData
from huey.exceptions import ConfigurationError
from huey.storage import BaseStorage
from huey.storage import PostgresStorage
from huey.storage import SqliteStorage
from huey.storage import postgres_ddl
from huey.storage import sanitize_table_prefix
import huey.storage as storage_module


DEFAULT_SQLITE_PATH = os.path.join('data', 'huey.sqlite')
STATE_FILENAME = 'huey_migration_state.json'
REPORT_FILENAME = 'huey_backfill_report.json'

VALID_PAIRS = (
    ('sqlite', 'sqlite'),
    ('sqlite', 'dual'),
    ('postgres', 'dual'),
    ('postgres', 'postgres'),
)


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------

def _to_text(value):
    if isinstance(value, str):
        return value
    if isinstance(value, bytes):
        return value.decode('utf-8')
    if isinstance(value, (bytearray, memoryview)):
        return bytes(value).decode('utf-8')
    return str(value)


def _to_bytes(value):
    if isinstance(value, bytes):
        return value
    if isinstance(value, (bytearray, memoryview)):
        return bytes(value)
    if isinstance(value, str):
        return value.encode('utf-8')
    return bytes(value)


def _norm_value(value):
    if isinstance(value, (bytes, bytearray, memoryview)):
        return bytes(value)
    return value


def _tuples_equal(a, b):
    if a is None or b is None:
        return a is None and b is None
    if len(a) != len(b):
        return False
    for x, y in zip(a, b):
        x = _norm_value(x)
        y = _norm_value(y)
        if isinstance(x, (int, float)) and isinstance(y, (int, float)):
            if float(x) != float(y):
                return False
        elif x != y:
            return False
    return True


def _setval_sql(seq):
    return "select setval('%s'::regclass, %%s, true)" % seq


def _setval_greatest_sql(seq):
    return ("select setval('%s'::regclass, greatest((select last_value from "
            "%s), %%s), true)" % (seq, seq))


def _row_lists_equal(rows_a, rows_b):
    if len(rows_a) != len(rows_b):
        return False
    for a, b in zip(rows_a, rows_b):
        if not _tuples_equal(a, b):
            return False
    return True


# ---------------------------------------------------------------------------
# Configuration defaults and backend state
# ---------------------------------------------------------------------------

def default_sqlite_path():
    return os.environ.get('HUEY_SQLITE_PATH') or DEFAULT_SQLITE_PATH


def default_pg_dsn():
    return os.environ.get('HUEY_PG_DSN')


def default_table_prefix():
    return os.environ.get('HUEY_TABLE_PREFIX') or 'huey'


def resolve_state_path(state_path=None, sqlite_path=None):
    if state_path:
        return state_path
    env_path = os.environ.get('HUEY_STATE_FILE')
    if env_path:
        return env_path
    sqlite_path = sqlite_path or default_sqlite_path()
    directory = os.path.dirname(os.path.abspath(sqlite_path))
    return os.path.join(directory, STATE_FILENAME)


def resolve_report_path(report_path=None, sqlite_path=None):
    if report_path:
        return report_path
    env_path = os.environ.get('HUEY_BACKFILL_REPORT')
    if env_path:
        return env_path
    sqlite_path = sqlite_path or default_sqlite_path()
    directory = os.path.dirname(os.path.abspath(sqlite_path))
    return os.path.join(directory, REPORT_FILENAME)


def validate_state(read_backend, write_backend):
    pair = (read_backend, write_backend)
    if pair not in VALID_PAIRS:
        raise ConfigurationError(
            'Invalid huey migration state: read_backend=%r write_backend=%r. '
            'Allowed pairs are: sqlite/sqlite, sqlite/dual, postgres/dual, '
            'postgres/postgres.' % (read_backend, write_backend))
    return {'read_backend': read_backend, 'write_backend': write_backend}


def read_state(state_path):
    if not os.path.exists(state_path):
        return {'read_backend': 'sqlite', 'write_backend': 'sqlite'}
    try:
        with open(state_path, 'r', encoding='utf-8') as fh:
            data = json.load(fh)
    except (ValueError, OSError) as exc:
        raise ConfigurationError(
            'Could not read huey migration state file %r: %s' %
            (state_path, exc))
    if not isinstance(data, dict):
        raise ConfigurationError(
            'Invalid huey migration state file %r: expected a JSON object' %
            state_path)
    return validate_state(data.get('read_backend'), data.get('write_backend'))


def write_state(state_path, read_backend, write_backend):
    state = validate_state(read_backend, write_backend)
    path = os.path.abspath(state_path)
    directory = os.path.dirname(path) or '.'
    os.makedirs(directory, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(prefix='.huey_state.', suffix='.tmp',
                                    dir=directory)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as fh:
            fh.write(json.dumps(state))
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_path, path)
    except BaseException:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        raise
    return state


def _write_json_file(path, data, indent=2):
    path = os.path.abspath(path)
    directory = os.path.dirname(path) or '.'
    os.makedirs(directory, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(prefix='.huey_json.', suffix='.tmp',
                                    dir=directory)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as fh:
            fh.write(json.dumps(data, indent=indent, ensure_ascii=False))
            fh.write('\n')
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_path, path)
    except BaseException:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        raise
    return path


def _connect_pg(pg_dsn, **kwargs):
    if not pg_dsn:
        raise ConfigurationError(
            'PostgreSQL DSN is required (pass --pg-dsn or set '
            'HUEY_PG_DSN).')
    psycopg = getattr(storage_module, 'psycopg', None)
    if psycopg is None:
        raise ConfigurationError(
            '"psycopg" python module not found, cannot use PostgreSQL '
            'storage backend. Run "pip install psycopg[binary]" to install.')
    return psycopg.connect(pg_dsn, **kwargs)


# ---------------------------------------------------------------------------
# Live migrating storage
# ---------------------------------------------------------------------------

class MigratingStorage(BaseStorage):
    """
    A storage implementation that switches between SQLite, PostgreSQL and a
    parity-preserving dual-write mode based on a small JSON state file.

    The state file is re-read on every operation, so a cutover applies to an
    already-running Huey/Consumer without re-creating the storage object.
    """
    priority = True

    def __init__(self, name='huey', sqlite_path=None, pg_dsn=None,
                 state_path=None, table_prefix='huey', blocking=True,
                 read_timeout=1, **pg_kwargs):
        self.name = name
        self.sqlite_path = (sqlite_path or os.environ.get('HUEY_SQLITE_PATH')
                            or DEFAULT_SQLITE_PATH)
        self.pg_dsn = pg_dsn if pg_dsn is not None else default_pg_dsn()
        self.table_prefix = table_prefix if table_prefix is not None else 'huey'
        self.blocking = blocking
        self.read_timeout = read_timeout
        self.pg_kwargs = dict(pg_kwargs)
        self.state_path = resolve_state_path(state_path, self.sqlite_path)
        self._lock = threading.RLock()
        self._backends_lock = threading.RLock()
        self._sqlite = None
        self._pg = None
        state = read_state(self.state_path)
        with self._backends_lock:
            self._ensure_backends(state)

    # -- state / backend lifecycle ---------------------------------------

    def state(self):
        """Return the current state (re-read from disk)."""
        return read_state(self.state_path)

    def _resolve(self):
        state = read_state(self.state_path)
        with self._backends_lock:
            self._ensure_backends(state)
        return state

    def _ensure_backends(self, state):
        read_backend = state['read_backend']
        write_backend = state['write_backend']
        need_sqlite = (read_backend == 'sqlite' or
                       write_backend in ('sqlite', 'dual'))
        need_pg = (read_backend == 'postgres' or
                   write_backend in ('dual', 'postgres'))
        if need_sqlite and self._sqlite is None:
            self._sqlite = SqliteStorage(self.name, filename=self.sqlite_path)
        if need_pg and self._pg is None:
            self._pg = PostgresStorage(
                self.name, dsn=self.pg_dsn, table_prefix=self.table_prefix,
                blocking=self.blocking, read_timeout=self.read_timeout,
                **self.pg_kwargs)

    def _read_backend(self):
        state = self._resolve()
        if state['read_backend'] == 'postgres':
            return self._pg
        return self._sqlite

    def _write_mode(self):
        return self._resolve()['write_backend']

    def close(self):
        with self._backends_lock:
            sqlite_backend, pg_backend = self._sqlite, self._pg
        closed = False
        if sqlite_backend is not None:
            closed = bool(sqlite_backend.close()) or closed
        if pg_backend is not None:
            closed = bool(pg_backend.close()) or closed
        return closed

    # -- SQLite helpers (key representation tolerant) ---------------------

    def _sqlite_key_lookup(self, curs, table, key_text):
        # Legacy Huey databases may contain keys stored as either TEXT or
        # BLOB.  Match either representation with the same text content and
        # return the stored (typeof, key) pair so updates hit the same row.
        curs.execute(
            'select typeof(key), key from %s where queue = ? and '
            'cast(key as text) = ? limit 1' % table,
            (self.name, key_text))
        return curs.fetchone()

    def _sqlite_key_for_write(self, curs, table, key):
        key_text = _to_text(key)
        found = self._sqlite_key_lookup(curs, table, key_text)
        if found is not None:
            return found[1]
        if isinstance(key, (bytes, bytearray, memoryview)):
            return sqlite3.Binary(_to_bytes(key))
        return key_text

    def _sqlite_read_peek(self, key):
        result = self._sqlite.peek_data(key)
        if result is not EmptyData:
            return result
        key_text = _to_text(key)
        with self._sqlite.db(commit=False) as curs:
            curs.execute('select value from kv where queue = ? and '
                         'cast(key as text) = ? limit 1',
                         (self.name, key_text))
            row = curs.fetchone()
        return row[0] if row is not None else EmptyData

    def _sqlite_read_has(self, key):
        if self._sqlite.has_data_for_key(key):
            return True
        key_text = _to_text(key)
        with self._sqlite.db(commit=False) as curs:
            curs.execute('select 1 from kv where queue = ? and '
                         'cast(key as text) = ? limit 1',
                         (self.name, key_text))
            return curs.fetchone() is not None

    # -- read-only operations (served by the read backend) ----------------

    def queue_size(self):
        return self._read_backend().queue_size()

    def enqueued_items(self, limit=None):
        return self._read_backend().enqueued_items(limit)

    def schedule_size(self):
        return self._read_backend().schedule_size()

    def scheduled_items(self, limit=None):
        return self._read_backend().scheduled_items(limit)

    def peek_data(self, key):
        state = self._resolve()
        if state['read_backend'] == 'postgres':
            return self._pg.peek_data(key)
        return self._sqlite_read_peek(key)

    def peek_many(self, keys):
        keys = list(keys)
        state = self._resolve()
        if state['read_backend'] == 'postgres':
            return self._pg.peek_many(keys)
        result = {}
        for key in keys:
            value = self._sqlite_read_peek(key)
            if value is not EmptyData:
                result[key] = value
        return result

    def has_data_for_key(self, key):
        state = self._resolve()
        if state['read_backend'] == 'postgres':
            return self._pg.has_data_for_key(key)
        return self._sqlite_read_has(key)

    def result_store_size(self):
        return self._read_backend().result_store_size()

    def result_items(self):
        return self._read_backend().result_items()

    def wait_result(self, key, timeout=None, backoff=1.15, max_delay=1.0):
        return self._read_backend().wait_result(
            key, timeout=timeout, backoff=backoff, max_delay=max_delay)

    # -- mutating operations ----------------------------------------------

    def enqueue(self, data, priority=None):
        mode = self._write_mode()
        if mode == 'sqlite':
            return self._sqlite.enqueue(data, priority)
        if mode == 'postgres':
            return self._pg.enqueue(data, priority)
        return self._dual_enqueue(data, priority)

    def dequeue(self):
        mode = self._write_mode()
        if mode == 'sqlite':
            return self._sqlite.dequeue()
        if mode == 'postgres':
            return self._pg.dequeue()
        return self._dual_dequeue()

    def flush_queue(self):
        mode = self._write_mode()
        if mode == 'sqlite':
            return self._sqlite.flush_queue()
        if mode == 'postgres':
            return self._pg.flush_queue()
        return self._dual_flush('flush_queue')

    def add_to_schedule(self, data, ts):
        mode = self._write_mode()
        if mode == 'sqlite':
            return self._sqlite.add_to_schedule(data, ts)
        if mode == 'postgres':
            return self._pg.add_to_schedule(data, ts)
        return self._dual_add_to_schedule(data, ts)

    def read_schedule(self, ts):
        mode = self._write_mode()
        if mode == 'sqlite':
            return self._sqlite.read_schedule(ts)
        if mode == 'postgres':
            return self._pg.read_schedule(ts)
        return self._dual_read_schedule(ts)

    def flush_schedule(self):
        mode = self._write_mode()
        if mode == 'sqlite':
            return self._sqlite.flush_schedule()
        if mode == 'postgres':
            return self._pg.flush_schedule()
        return self._dual_flush('flush_schedule')

    def put_data(self, key, value, is_result=False):
        mode = self._write_mode()
        if mode == 'sqlite':
            return self._sqlite.put_data(key, value, is_result)
        if mode == 'postgres':
            return self._pg.put_data(key, value, is_result)
        return self._dual_put_data(key, value, is_result)

    def pop_data(self, key):
        mode = self._write_mode()
        if mode == 'sqlite':
            return self._sqlite.pop_data(key)
        if mode == 'postgres':
            return self._pg.pop_data(key)
        return self._dual_pop_data(key)

    def delete_data(self, key):
        mode = self._write_mode()
        if mode == 'sqlite':
            return self._sqlite.delete_data(key)
        if mode == 'postgres':
            return self._pg.delete_data(key)
        return self._dual_delete_data(key)

    def put_if_empty(self, key, value):
        mode = self._write_mode()
        if mode == 'sqlite':
            return self._sqlite.put_if_empty(key, value)
        if mode == 'postgres':
            return self._pg.put_if_empty(key, value)
        return self._dual_put_if_empty(key, value)

    def incr(self, key, amount=1):
        mode = self._write_mode()
        if mode == 'sqlite':
            return self._sqlite.incr(key, amount)
        if mode == 'postgres':
            return self._pg.incr(key, amount)
        return self._dual_incr(key, amount)

    def delete_counter(self, key):
        mode = self._write_mode()
        if mode == 'sqlite':
            return self._sqlite.delete_counter(key)
        if mode == 'postgres':
            return self._pg.delete_counter(key)
        return self._dual_delete_counter(key)

    def flush_results(self):
        mode = self._write_mode()
        if mode == 'sqlite':
            return self._sqlite.flush_results()
        if mode == 'postgres':
            return self._pg.flush_results()
        return self._dual_flush('flush_results')

    def flush_counters(self):
        mode = self._write_mode()
        if mode == 'sqlite':
            return self._sqlite.flush_counters()
        if mode == 'postgres':
            return self._pg.flush_counters()
        return self._dual_flush('flush_counters')

    def flush_all(self):
        mode = self._write_mode()
        if mode == 'sqlite':
            return self._sqlite.flush_all()
        if mode == 'postgres':
            return self._pg.flush_all()
        with self._lock:
            self._sqlite.flush_all()
            self._pg.flush_all()

    def _dual_flush(self, method):
        with self._lock:
            getattr(self._sqlite, method)()
            getattr(self._pg, method)()

    # -- dual-write implementations ---------------------------------------

    def _dual_enqueue(self, data, priority=None):
        sqlite_backend, pg = self._sqlite, self._pg
        data = _to_bytes(data)
        priority = priority or 0
        with self._lock:
            with sqlite_backend.db(commit=True) as sc:
                sc.execute('select coalesce(max(id), 0) from task')
                sqlite_max = int(sc.fetchone()[0])
                with pg._transaction() as pc:
                    pc.execute('select coalesce(max(id), 0) from %s' %
                               pg._task_tbl)
                    pg_max = int(pc.fetchone()[0])
                    new_id = max(sqlite_max, pg_max) + 1
                    sc.execute('insert into task (id, queue, data, priority) '
                               'values (?, ?, ?, ?)',
                               (new_id, self.name,
                                sqlite_backend.to_blob(data), priority))
                    pc.execute(
                        'with inserted as (insert into %s '
                        '(id, queue, data, priority) values '
                        '(%%s, %%s, %%s, %%s) returning id) '
                        'select pg_notify(%%s, \'\') from inserted' %
                        pg._task_tbl,
                        (new_id, self.name, data, priority, pg._channel))
                    pc.execute(_setval_greatest_sql(pg._task_seq), (new_id,))

    def _dual_add_to_schedule(self, data, ts):
        sqlite_backend, pg = self._sqlite, self._pg
        data = _to_bytes(data)
        timestamp = float(ts.timestamp())
        with self._lock:
            with sqlite_backend.db(commit=True) as sc:
                sc.execute('select coalesce(max(id), 0) from schedule')
                sqlite_max = int(sc.fetchone()[0])
                with pg._transaction() as pc:
                    pc.execute('select coalesce(max(id), 0) from %s' %
                               pg._schedule_tbl)
                    pg_max = int(pc.fetchone()[0])
                    new_id = max(sqlite_max, pg_max) + 1
                    sc.execute('insert into schedule (id, queue, data, '
                               'timestamp) values (?, ?, ?, ?)',
                               (new_id, self.name,
                                sqlite_backend.to_blob(data), timestamp))
                    pc.execute(
                        'insert into %s (id, queue, data, timestamp) '
                        'values (%%s, %%s, %%s, %%s)' % pg._schedule_tbl,
                        (new_id, self.name, data, timestamp))
                    pc.execute(_setval_greatest_sql(pg._schedule_seq), (new_id,))

    def _dual_dequeue_once(self):
        sqlite_backend, pg = self._sqlite, self._pg
        with self._lock:
            with sqlite_backend.db(commit=True) as sc:
                sc.execute('select id, data from task where queue = ? '
                           'order by priority desc, id limit 1', (self.name,))
                sqlite_row = sc.fetchone()
                with pg._transaction() as pc:
                    pc.execute(
                        'select id, data from %s where queue = %%s '
                        'order by priority desc, id limit 1 '
                        'for update skip locked' % pg._task_tbl,
                        (self.name,))
                    pg_row = pc.fetchone()
                    if not _tuples_equal(sqlite_row, pg_row):
                        raise ConfigurationError(
                            'huey migration parity error: task queue differs '
                            'between SQLite and PostgreSQL (sqlite=%r, '
                            'postgres=%r)' % (sqlite_row, pg_row))
                    if sqlite_row is None:
                        return None
                    sc.execute('delete from task where id = ?',
                               (sqlite_row[0],))
                    if sc.rowcount != 1:
                        raise ConfigurationError(
                            'huey migration parity error: concurrent SQLite '
                            'dequeue detected')
                    pc.execute('delete from %s where id = %%s' % pg._task_tbl,
                               (pg_row[0],))
                    if pc.rowcount != 1:
                        raise ConfigurationError(
                            'huey migration parity error: concurrent '
                            'PostgreSQL dequeue detected')
                    return _to_bytes(sqlite_row[1])

    def _dual_dequeue(self):
        data = self._dual_dequeue_once()
        if data is not None:
            return data
        if not self.blocking:
            return None
        pg = self._pg
        pg._get_listener()
        data = self._dual_dequeue_once()
        if data is not None:
            return data
        timeout = self.read_timeout
        deadline = None if timeout is None else time.monotonic() + timeout
        while True:
            if deadline is None:
                remaining = None
            else:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return None
            if not pg._wait_notify(remaining):
                return None
            data = self._dual_dequeue_once()
            if data is not None:
                return data

    def _dual_read_schedule(self, ts):
        sqlite_backend, pg = self._sqlite, self._pg
        timestamp = float(ts.timestamp())
        with self._lock:
            with sqlite_backend.db(commit=True) as sc:
                sc.execute('select id, timestamp, data from schedule '
                           'where queue = ? and timestamp <= ? '
                           'order by timestamp, id',
                           (self.name, timestamp))
                sqlite_rows = sc.fetchall()
                with pg._transaction() as pc:
                    pc.execute(
                        'select id, timestamp, data from %s where queue = %%s '
                        'and timestamp <= %%s order by timestamp, id '
                        'for update skip locked' % pg._schedule_tbl,
                        (self.name, timestamp))
                    pg_rows = pc.fetchall()
                    if not _row_lists_equal(sqlite_rows, pg_rows):
                        raise ConfigurationError(
                            'huey migration parity error: schedule differs '
                            'between SQLite and PostgreSQL (sqlite=%r, '
                            'postgres=%r)' % (sqlite_rows, pg_rows))
                    if not sqlite_rows:
                        return []
                    sqlite_ids = [row[0] for row in sqlite_rows]
                    pg_ids = [row[0] for row in pg_rows]
                    placeholders = ','.join('?' * len(sqlite_ids))
                    sc.execute('delete from schedule where id in (%s)' %
                               placeholders, sqlite_ids)
                    if sc.rowcount != len(sqlite_ids):
                        raise ConfigurationError(
                            'huey migration parity error: concurrent SQLite '
                            'read_schedule detected')
                    pc.execute('delete from %s where id = any(%%s)' %
                               pg._schedule_tbl, (pg_ids,))
                    if pc.rowcount != len(pg_ids):
                        raise ConfigurationError(
                            'huey migration parity error: concurrent '
                            'PostgreSQL read_schedule detected')
                    return [_to_bytes(row[2]) for row in sqlite_rows]

    def _dual_put_data(self, key, value, is_result=False):
        sqlite_backend, pg = self._sqlite, self._pg
        key_text = _to_text(key)
        value = _to_bytes(value)
        with self._lock:
            with sqlite_backend.db(commit=True) as sc:
                stored_key = self._sqlite_key_for_write(sc, 'kv', key)
                with pg._transaction() as pc:
                    sc.execute(
                        'insert or replace into kv (queue, key, value) '
                        'values (?, ?, ?)',
                        (self.name, stored_key,
                         sqlite_backend.to_blob(value)))
                    pc.execute(
                        'insert into %s (queue, key, value) '
                        'values (%%s, %%s, %%s) on conflict (queue, key) '
                        'do update set value = excluded.value' % pg._kv_tbl,
                        (self.name, key_text, value))

    def _dual_pop_data(self, key):
        sqlite_backend, pg = self._sqlite, self._pg
        key_text = _to_text(key)
        with self._lock:
            with sqlite_backend.db(commit=True) as sc:
                found = self._sqlite_key_lookup(sc, 'kv', key_text)
                sqlite_value = None
                if found is not None:
                    sc.execute('select value from kv where queue = ? and '
                               'key = ?', (self.name, found[1]))
                    row = sc.fetchone()
                    if row is not None:
                        sqlite_value = _to_bytes(row[0])
                with pg._transaction() as pc:
                    pc.execute(
                        'select value from %s where queue = %%s and key = %%s '
                        'for update' % pg._kv_tbl,
                        (self.name, key_text))
                    row = pc.fetchone()
                    pg_value = _to_bytes(row[0]) if row is not None else None
                    if ((sqlite_value is None) != (pg_value is None) or
                            (sqlite_value is not None and
                             sqlite_value != pg_value)):
                        raise ConfigurationError(
                            'huey migration parity error: pop_data mismatch for '
                            'key %r (sqlite=%r, postgres=%r)' %
                            (key_text, sqlite_value, pg_value))
                    if sqlite_value is None:
                        return EmptyData
                    sc.execute('delete from kv where queue = ? and key = ?',
                               (self.name, found[1]))
                    if sc.rowcount != 1:
                        raise ConfigurationError(
                            'huey migration parity error: concurrent SQLite '
                            'pop_data detected')
                    pc.execute(
                        'delete from %s where queue = %%s and key = %%s' %
                        pg._kv_tbl, (self.name, key_text))
                    if pc.rowcount != 1:
                        raise ConfigurationError(
                            'huey migration parity error: concurrent '
                            'PostgreSQL pop_data detected')
                    return sqlite_value

    def _dual_delete_data(self, key):
        sqlite_backend, pg = self._sqlite, self._pg
        key_text = _to_text(key)
        with self._lock:
            with sqlite_backend.db(commit=True) as sc:
                found = self._sqlite_key_lookup(sc, 'kv', key_text)
                sqlite_exists = found is not None
                with pg._transaction() as pc:
                    pc.execute(
                        'select 1 from %s where queue = %%s and key = %%s '
                        'for update' % pg._kv_tbl, (self.name, key_text))
                    pg_exists = pc.fetchone() is not None
                    if sqlite_exists != pg_exists:
                        raise ConfigurationError(
                            'huey migration parity error: delete_data existence '
                            'mismatch for key %r (sqlite=%r, postgres=%r)' %
                            (key_text, sqlite_exists, pg_exists))
                    if not sqlite_exists:
                        return False
                    sc.execute('delete from kv where queue = ? and key = ?',
                               (self.name, found[1]))
                    if sc.rowcount != 1:
                        raise ConfigurationError(
                            'huey migration parity error: concurrent SQLite '
                            'delete_data detected')
                    pc.execute(
                        'delete from %s where queue = %%s and key = %%s' %
                        pg._kv_tbl, (self.name, key_text))
                    if pc.rowcount != 1:
                        raise ConfigurationError(
                            'huey migration parity error: concurrent '
                            'PostgreSQL delete_data detected')
                    return True

    def _dual_put_if_empty(self, key, value):
        sqlite_backend, pg = self._sqlite, self._pg
        key_text = _to_text(key)
        value = _to_bytes(value)
        with self._lock:
            with sqlite_backend.db(commit=True) as sc:
                found = self._sqlite_key_lookup(sc, 'kv', key_text)
                sqlite_exists = found is not None
                with pg._transaction() as pc:
                    pc.execute(
                        'select 1 from %s where queue = %%s and key = %%s '
                        'for update' % pg._kv_tbl, (self.name, key_text))
                    pg_exists = pc.fetchone() is not None
                    if sqlite_exists != pg_exists:
                        raise ConfigurationError(
                            'huey migration parity error: put_if_empty existence '
                            'mismatch for key %r (sqlite=%r, postgres=%r)' %
                            (key_text, sqlite_exists, pg_exists))
                    if sqlite_exists:
                        return False
                    stored_key = self._sqlite_key_for_write(sc, 'kv', key)
                    sc.execute('insert into kv (queue, key, value) '
                               'values (?, ?, ?)',
                               (self.name, stored_key,
                                sqlite_backend.to_blob(value)))
                    pc.execute(
                        'insert into %s (queue, key, value) '
                        'values (%%s, %%s, %%s) on conflict (queue, key) '
                        'do nothing returning 1' % pg._kv_tbl,
                        (self.name, key_text, value))
                    if pc.fetchone() is None:
                        raise ConfigurationError(
                            'huey migration parity error: put_if_empty conflict '
                            'in PostgreSQL for key %r' % key_text)
                    return True

    def _dual_incr(self, key, amount=1):
        sqlite_backend, pg = self._sqlite, self._pg
        key_text = _to_text(key)
        amount = int(amount)
        with self._lock:
            with sqlite_backend.db(commit=True) as sc:
                stored_key = self._sqlite_key_for_write(sc, 'counter', key)
                with pg._transaction() as pc:
                    sc.execute(
                        'insert into counter (queue, key, value) '
                        'values (?, ?, ?) on conflict (queue, key) '
                        'do update set value = value + ? returning value',
                        (self.name, stored_key, amount, amount))
                    sqlite_row = sc.fetchone()
                    sqlite_value = (int(sqlite_row[0])
                                    if sqlite_row is not None else None)
                    pc.execute(
                        'insert into %s (queue, key, value) '
                        'values (%%s, %%s, %%s) on conflict (queue, key) '
                        'do update set value = ' % pg._counter_tbl +
                        pg._counter_tbl + '.value + excluded.value '
                        'returning value',
                        (self.name, key_text, amount))
                    pg_row = pc.fetchone()
                    pg_value = (int(pg_row[0])
                                if pg_row is not None else None)
                    if sqlite_value != pg_value:
                        raise ConfigurationError(
                            'huey migration parity error: incr returned %r '
                            '(SQLite) vs %r (PostgreSQL) for key %r' %
                            (sqlite_value, pg_value, key_text))
                    return pg_value

    def _dual_delete_counter(self, key):
        sqlite_backend, pg = self._sqlite, self._pg
        key_text = _to_text(key)
        with self._lock:
            with sqlite_backend.db(commit=True) as sc:
                found = self._sqlite_key_lookup(sc, 'counter', key_text)
                with pg._transaction() as pc:
                    pc.execute(
                        'delete from %s where queue = %%s and key = %%s '
                        'returning 1' % pg._counter_tbl,
                        (self.name, key_text))
                    pg_deleted = pc.fetchone() is not None
                    sqlite_deleted = False
                    if found is not None:
                        sc.execute('delete from counter where queue = ? and '
                                   'key = ?', (self.name, found[1]))
                        sqlite_deleted = sc.rowcount > 0
                    if sqlite_deleted != pg_deleted:
                        raise ConfigurationError(
                            'huey migration parity error: delete_counter '
                            'mismatch for key %r (sqlite=%r, postgres=%r)' %
                            (key_text, sqlite_deleted, pg_deleted))


# Backwards/forwards friendly alias.
MigrationStorage = MigratingStorage


def open_storage(name='huey', sqlite_path=None, pg_dsn=None, state_path=None,
                 table_prefix='huey', blocking=True, read_timeout=1, **pg_kwargs):
    """
    Return a live :class:`MigratingStorage` for the given queue.

    Usable as ``Huey(name=..., storage_class=open_storage, sqlite_path=...,
    pg_dsn=..., state_path=..., table_prefix=...)``.
    """
    return MigratingStorage(
        name=name, sqlite_path=sqlite_path, pg_dsn=pg_dsn,
        state_path=state_path, table_prefix=table_prefix, blocking=blocking,
        read_timeout=read_timeout, **pg_kwargs)


# ---------------------------------------------------------------------------
# SQLite -> PostgreSQL copy / verification
# ---------------------------------------------------------------------------

def _load_sqlite_data(sqlite_path):
    conn = sqlite3.connect(sqlite_path)
    try:
        curs = conn.cursor()
        curs.execute('select id, queue, data, priority from task')
        tasks = [(int(row[0]), _to_text(row[1]), _to_bytes(row[2]),
                  float(row[3])) for row in curs.fetchall()]
        curs.execute('select id, queue, data, timestamp from schedule')
        schedules = [(int(row[0]), _to_text(row[1]), _to_bytes(row[2]),
                      float(row[3])) for row in curs.fetchall()]
        curs.execute('select queue, key, value from kv')
        kvs = [(_to_text(row[0]), _to_text(row[1]), _to_bytes(row[2]))
               for row in curs.fetchall()]
        curs.execute('select queue, key, value from counter')
        counters = [(_to_text(row[0]), _to_text(row[1]), int(row[2]))
                    for row in curs.fetchall()]
    finally:
        conn.close()
    return {'task': tasks, 'schedule': schedules, 'kv': kvs,
            'counter': counters}


def _load_pg_data(conn, names):
    with conn.cursor() as curs:
        curs.execute('select id, queue, data, priority from %s' %
                     names['task'])
        tasks = [(int(row[0]), _to_text(row[1]), _to_bytes(row[2]),
                  float(row[3])) for row in curs.fetchall()]
        curs.execute('select id, queue, data, timestamp from %s' %
                     names['schedule'])
        schedules = [(int(row[0]), _to_text(row[1]), _to_bytes(row[2]),
                      float(row[3])) for row in curs.fetchall()]
        curs.execute('select queue, key, value from %s' % names['kv'])
        kvs = [(_to_text(row[0]), _to_text(row[1]), _to_bytes(row[2]))
               for row in curs.fetchall()]
        curs.execute('select queue, key, value from %s' % names['counter'])
        counters = [(_to_text(row[0]), _to_text(row[1]), int(row[2]))
                    for row in curs.fetchall()]
    return {'task': tasks, 'schedule': schedules, 'kv': kvs,
            'counter': counters}


def _digest(table, rows):
    objects = []
    for row in rows:
        if table == 'task':
            id_, queue, data, priority = row
            sort_key = (int(id_),)
            obj = {'id': int(id_), 'queue': _to_text(queue),
                   'data': _to_bytes(data).hex(),
                   'priority': float(priority)}
        elif table == 'schedule':
            id_, queue, data, timestamp = row
            sort_key = (int(id_),)
            obj = {'id': int(id_), 'queue': _to_text(queue),
                   'data': _to_bytes(data).hex(),
                   'timestamp': float(timestamp)}
        elif table == 'kv':
            queue, key, value = row
            sort_key = (_to_text(queue), _to_text(key))
            obj = {'queue': _to_text(queue), 'key': _to_text(key),
                   'value': _to_bytes(value).hex()}
        else:
            queue, key, value = row
            sort_key = (_to_text(queue), _to_text(key))
            obj = {'queue': _to_text(queue), 'key': _to_text(key),
                   'value': int(value)}
        objects.append((sort_key, obj))
    objects.sort(key=lambda item: item[0])
    lines = [json.dumps(obj, sort_keys=True, separators=(',', ':'),
                        ensure_ascii=False) for _, obj in objects]
    payload = ('\n'.join(lines) + '\n') if lines else ''
    return hashlib.sha256(payload.encode('utf-8')).hexdigest()


def _compare_data(source, target, inserted):
    tables = {}
    all_ok = True
    for table in ('task', 'schedule', 'kv', 'counter'):
        source_rows = source[table]
        target_rows = target[table]
        if table in ('task', 'schedule'):
            target_map = dict((int(row[0]), row) for row in target_rows)
            source_keys = set(int(row[0]) for row in source_rows)
            def key_of(row):
                return int(row[0])
        else:
            target_map = dict(((row[0], row[1]), row) for row in target_rows)
            source_keys = set((row[0], row[1]) for row in source_rows)
            def key_of(row):
                return (row[0], row[1])
        matched = 0
        projected = []
        for source_row in source_rows:
            target_row = target_map.get(key_of(source_row))
            if target_row is None:
                continue
            if table == 'counter':
                if int(target_row[2]) >= int(source_row[2]):
                    matched += 1
                    projected.append((target_row[0], target_row[1],
                                      int(source_row[2])))
            else:
                if _tuples_equal(target_row, source_row):
                    matched += 1
                    projected.append(target_row)
        extra_target_count = sum(1 for row in target_rows
                                 if key_of(row) not in source_keys)
        source_digest = _digest(table, source_rows)
        target_digest = _digest(table, projected)
        source_count = len(source_rows)
        target_count = len(target_rows)
        ok = (matched == source_count) and (source_digest == target_digest)
        all_ok = all_ok and ok
        tables[table] = {
            'source_count': source_count,
            'target_count': target_count,
            'matched_source_count': matched,
            'extra_target_count': extra_target_count,
            'source_sha256': source_digest,
            'target_sha256': target_digest,
            'inserted_this_run': int(inserted.get(table, 0)),
            'ok': bool(ok),
        }
    return tables, all_ok


def _copy_rows(conn, names, data):
    inserted = {'task': 0, 'schedule': 0, 'kv': 0, 'counter': 0}
    with conn.cursor() as curs:
        for row in data['task']:
            curs.execute(
                'insert into %s (id, queue, data, priority) '
                'values (%%s, %%s, %%s, %%s) on conflict (id) do nothing '
                'returning 1' % names['task'], row)
            if curs.fetchone() is not None:
                inserted['task'] += 1
        for row in data['schedule']:
            curs.execute(
                'insert into %s (id, queue, data, timestamp) '
                'values (%%s, %%s, %%s, %%s) on conflict (id) do nothing '
                'returning 1' % names['schedule'], row)
            if curs.fetchone() is not None:
                inserted['schedule'] += 1
        for row in data['kv']:
            curs.execute(
                'insert into %s (queue, key, value) values (%%s, %%s, %%s) '
                'on conflict (queue, key) do nothing returning 1' %
                names['kv'], row)
            if curs.fetchone() is not None:
                inserted['kv'] += 1
        for row in data['counter']:
            curs.execute(
                'insert into %s (queue, key, value) values (%%s, %%s, %%s) '
                'on conflict (queue, key) do nothing returning 1' %
                names['counter'], row)
            if curs.fetchone() is not None:
                inserted['counter'] += 1
            else:
                # Never lower a live (already incremented) counter.
                curs.execute(
                    'update %s set value = greatest(value, %%s) '
                    'where queue = %%s and key = %%s' % names['counter'],
                    (row[2], row[0], row[1]))
    return inserted


def _prepare_sequences(curs, names, maxima):
    result = {}
    for table, seq in (('task', names['task_seq']),
                       ('schedule', names['schedule_seq'])):
        max_id = int(maxima.get(table, 0))
        curs.execute('select last_value, is_called from %s' % seq)
        last_value, is_called = curs.fetchone()
        last_value = int(last_value)
        if ((is_called and last_value < max_id) or
                ((not is_called) and last_value <= max_id)):
            curs.execute(_setval_sql(seq), (max_id,))
            last_value = max_id
            is_called = True
        result[table] = (last_value if is_called
                         else max(last_value - 1, 0))
    return result


def _advance_sequences(curs, names):
    # Advance to at least the maximum id currently present in the target
    # (never lowering a sequence that is already further ahead).
    result = {}
    for table, seq in (('task', names['task_seq']),
                       ('schedule', names['schedule_seq'])):
        curs.execute('select coalesce(max(id), 0) from %s' % names[table])
        max_id = int(curs.fetchone()[0])
        curs.execute('select last_value, is_called from %s' % seq)
        last_value, is_called = curs.fetchone()
        last_value = int(last_value)
        if ((is_called and last_value < max_id) or
                ((not is_called) and last_value <= max_id)):
            curs.execute(_setval_sql(seq), (max_id,))
            last_value = max_id
            is_called = True
        result[table] = (last_value if is_called
                         else max(last_value - 1, 0))
    return result


def _sqlite_maxima(sqlite_path):
    conn = sqlite3.connect(sqlite_path)
    try:
        curs = conn.cursor()
        curs.execute('select coalesce(max(id), 0) from task')
        task_max = int(curs.fetchone()[0])
        curs.execute('select coalesce(max(id), 0) from schedule')
        schedule_max = int(curs.fetchone()[0])
    finally:
        conn.close()
    return {'task': task_max, 'schedule': schedule_max}


def _verify(sqlite_path, pg_dsn, names):
    # The target may be a live superset (concurrent dual-writes).  Read the
    # source again for each attempt so an in-flight dual-write is retried
    # rather than reported as a mismatch.
    pg_conn = _connect_pg(pg_dsn, autocommit=True)
    try:
        tables = None
        all_ok = False
        for attempt in range(8):
            source = _load_sqlite_data(sqlite_path)
            target = _load_pg_data(pg_conn, names)
            tables, all_ok = _compare_data(source, target, {})
            if all_ok:
                break
            if attempt < 7:
                time.sleep(0.05)
        return tables, all_ok
    finally:
        pg_conn.close()


# ---------------------------------------------------------------------------
# Public operations (also exposed through the CLI)
# ---------------------------------------------------------------------------

def prepare(sqlite_path=None, pg_dsn=None, table_prefix=None):
    sqlite_path = sqlite_path or default_sqlite_path()
    if pg_dsn is None:
        pg_dsn = default_pg_dsn()
    if table_prefix is None:
        table_prefix = default_table_prefix()
    prefix = sanitize_table_prefix(table_prefix)
    if not os.path.exists(sqlite_path):
        raise ConfigurationError('SQLite database not found: %s' %
                                 sqlite_path)
    maxima = _sqlite_maxima(sqlite_path)
    names, statements = postgres_ddl(prefix)
    conn = _connect_pg(pg_dsn)
    try:
        with conn.cursor() as curs:
            for statement in statements:
                curs.execute(statement)
            sequences = _prepare_sequences(curs, names, maxima)
        conn.commit()
    except BaseException:
        try:
            conn.rollback()
        except Exception:
            pass
        raise
    finally:
        conn.close()
    return {'status': 'ok', 'table_prefix': prefix,
            'sequences': sequences}


def backfill(sqlite_path=None, pg_dsn=None, table_prefix=None,
             report_path=None):
    sqlite_path = sqlite_path or default_sqlite_path()
    if pg_dsn is None:
        pg_dsn = default_pg_dsn()
    if table_prefix is None:
        table_prefix = default_table_prefix()
    prefix = sanitize_table_prefix(table_prefix)
    report_path = resolve_report_path(report_path, sqlite_path)
    if not os.path.exists(sqlite_path):
        raise ConfigurationError('SQLite database not found: %s' %
                                 sqlite_path)
    source = _load_sqlite_data(sqlite_path)
    names, statements = postgres_ddl(prefix)
    conn = _connect_pg(pg_dsn)
    inserted = {'task': 0, 'schedule': 0, 'kv': 0, 'counter': 0}
    try:
        with conn.cursor() as curs:
            for statement in statements:
                curs.execute(statement)
        conn.commit()
        with conn.cursor() as curs:
            inserted = _copy_rows(conn, names, source)
            _advance_sequences(curs, names)
        conn.commit()
    except BaseException:
        try:
            conn.rollback()
        except Exception:
            pass
        raise
    finally:
        conn.close()
    tables, all_ok = _verify(sqlite_path, pg_dsn, names)
    for table in tables:
        tables[table]['inserted_this_run'] = int(inserted.get(table, 0))
    report = {
        'status': 'ok' if all_ok else 'mismatch',
        'sqlite': os.path.abspath(sqlite_path),
        'table_prefix': prefix,
        'tables': tables,
    }
    _write_json_file(report_path, report)
    return report


def cutover(read_backend, write_backend, state_path=None, pg_dsn=None,
            sqlite_path=None):
    state = validate_state(read_backend, write_backend)
    needs_pg = (state['read_backend'] == 'postgres' or
                state['write_backend'] in ('dual', 'postgres'))
    if needs_pg:
        dsn = pg_dsn if pg_dsn is not None else default_pg_dsn()
        if not dsn:
            raise ConfigurationError(
                'PostgreSQL DSN is required for this migration state '
                '(pass --pg-dsn or set HUEY_PG_DSN).')
    path = resolve_state_path(state_path, sqlite_path)
    return write_state(path, state['read_backend'], state['write_backend'])


def status(state_path=None, sqlite_path=None):
    return read_state(resolve_state_path(state_path, sqlite_path))


# ---------------------------------------------------------------------------
# Command line interface
# ---------------------------------------------------------------------------

def _build_parser():
    parser = argparse.ArgumentParser(
        prog='python -m huey.migration',
        description='Huey online SQLite -> PostgreSQL migration tooling.')
    sub = parser.add_subparsers(dest='command')

    p_prepare = sub.add_parser(
        'prepare', help='create PostgreSQL tables and pre-seed sequences')
    p_prepare.add_argument('--sqlite', default=None,
                           help='path to the legacy SQLite database')
    p_prepare.add_argument('--pg-dsn', default=None,
                           help='PostgreSQL DSN')
    p_prepare.add_argument('--table-prefix', default=None,
                           help='PostgreSQL table prefix')

    p_backfill = sub.add_parser(
        'backfill', help='copy SQLite rows into PostgreSQL and verify')
    p_backfill.add_argument('--sqlite', default=None,
                            help='path to the legacy SQLite database')
    p_backfill.add_argument('--pg-dsn', default=None,
                            help='PostgreSQL DSN')
    p_backfill.add_argument('--table-prefix', default=None,
                            help='PostgreSQL table prefix')
    p_backfill.add_argument('--report', default=None,
                            help='path for the JSON verification report')

    p_cutover = sub.add_parser(
        'cutover', help='atomically update the read/write backend state')
    p_cutover.add_argument('--read', required=True,
                           choices=['sqlite', 'postgres'])
    p_cutover.add_argument('--write', required=True,
                           choices=['sqlite', 'dual', 'postgres'])
    p_cutover.add_argument('--state', default=None,
                           help='path to the migration state file')
    p_cutover.add_argument('--pg-dsn', default=None,
                           help='PostgreSQL DSN')
    p_cutover.add_argument('--sqlite', default=None,
                           help='SQLite path used to resolve the default '
                                'state location')

    p_status = sub.add_parser('status', help='print the current state JSON')
    p_status.add_argument('--state', default=None,
                          help='path to the migration state file')
    p_status.add_argument('--sqlite', default=None,
                          help='SQLite path used to resolve the default '
                               'state location')
    return parser


def main(argv=None):
    parser = _build_parser()
    args = parser.parse_args(argv)
    if not getattr(args, 'command', None):
        parser.print_help(sys.stderr)
        return 2
    try:
        if args.command == 'prepare':
            summary = prepare(
                sqlite_path=args.sqlite, pg_dsn=args.pg_dsn,
                table_prefix=args.table_prefix)
            print(json.dumps(summary))
            return 0
        elif args.command == 'backfill':
            report = backfill(
                sqlite_path=args.sqlite, pg_dsn=args.pg_dsn,
                table_prefix=args.table_prefix, report_path=args.report)
            summary = {
                'status': report['status'],
                'sqlite': report['sqlite'],
                'table_prefix': report['table_prefix'],
                'tables': dict((table, {
                    'ok': info['ok'],
                    'inserted_this_run': info['inserted_this_run'],
                    'source_count': info['source_count'],
                    'target_count': info['target_count'],
                }) for table, info in report['tables'].items()),
            }
            print(json.dumps(summary))
            return 0 if report['status'] == 'ok' else 1
        elif args.command == 'cutover':
            state = cutover(
                args.read, args.write, state_path=args.state,
                pg_dsn=args.pg_dsn, sqlite_path=args.sqlite)
            state_file = resolve_state_path(args.state, args.sqlite)
            output = {
                'status': 'ok',
                'read_backend': state['read_backend'],
                'write_backend': state['write_backend'],
                'state': state,
                'state_path': os.path.abspath(state_file),
            }
            print(json.dumps(output))
            return 0
        elif args.command == 'status':
            state = status(state_path=args.state, sqlite_path=args.sqlite)
            print(json.dumps(state))
            return 0
    except ConfigurationError as exc:
        print(json.dumps({'status': 'error', 'error': str(exc)}),
              file=sys.stderr)
        return 2
    except Exception as exc:
        print(json.dumps({'status': 'error',
                          'error': '%s: %s' % (type(exc).__name__, exc)}),
              file=sys.stderr)
        return 2
    return 2


if __name__ == '__main__':
    sys.exit(main())
