"""Online SQLite -> PostgreSQL migration tooling for Huey.

This module provides:

* ``open_storage`` / :class:`MigratingStorage`: a live storage that consults
  a small JSON state file on every operation, allowing an online cutover
  between SQLite and PostgreSQL (with a dual-write transition phase).
* ``backfill`` / ``python -m huey.migration backfill``: copy rows from a
  legacy SQLite queue database into PostgreSQL and verify them.
* ``cutover`` / ``status`` CLI commands for changing/inspecting state.
"""

import argparse
import hashlib
import json
import os
import pathlib
import sqlite3
import sys
import tempfile
import threading
import time

from huey.constants import EmptyData
from huey.exceptions import ConfigurationError
from huey.storage import BaseStorage
from huey.storage import PeekManyResult
from huey.storage import PostgresStorage
from huey.storage import SqliteStorage
from huey.storage import clean_table_prefix
from huey.storage import postgres_table_ddl
from huey.storage import psycopg
from huey.storage import _storage_bytes as to_bytes
from huey.storage import _storage_key_text as key_text


VALID_READ_BACKENDS = ('sqlite', 'postgres')
VALID_WRITE_BACKENDS = ('sqlite', 'dual', 'postgres')
VALID_STATES = frozenset([
    ('sqlite', 'sqlite'),
    ('sqlite', 'dual'),
    ('postgres', 'dual'),
    ('postgres', 'postgres'),
])

DEFAULT_STATE = {'read_backend': 'sqlite', 'write_backend': 'sqlite'}
STATE_FILENAME = 'huey_migration_state.json'
BACKFILL_TABLES = ('task', 'schedule', 'kv', 'counter')


# --- state file helpers ---------------------------------------------------

def default_sqlite_path():
    return os.environ.get('HUEY_SQLITE_PATH') or os.path.join('data',
                                                               'huey.sqlite')


def resolve_sqlite_path(sqlite_path=None):
    return sqlite_path or default_sqlite_path()


def resolve_state_path(sqlite_path=None, state_path=None):
    if state_path:
        return os.path.abspath(state_path)
    env = os.environ.get('HUEY_STATE_FILE')
    if env:
        return os.path.abspath(env)
    sqlite_abs = os.path.abspath(resolve_sqlite_path(sqlite_path))
    return os.path.join(os.path.dirname(sqlite_abs), STATE_FILENAME)


def default_state():
    return dict(DEFAULT_STATE)


def normalize_state(state):
    if not isinstance(state, dict):
        raise ConfigurationError('Invalid migration state: expected a JSON '
                                 'object.')
    read_backend = state.get('read_backend')
    write_backend = state.get('write_backend')
    if (read_backend, write_backend) not in VALID_STATES:
        raise ConfigurationError(
            'Invalid migration state: read_backend=%r, write_backend=%r. '
            'Allowed states are sqlite/sqlite, sqlite/dual, '
            'postgres/dual and postgres/postgres.' %
            (read_backend, write_backend))
    return {'read_backend': read_backend, 'write_backend': write_backend}


def needs_postgres(state):
    return (state['write_backend'] in ('dual', 'postgres') or
            state['read_backend'] == 'postgres')


def load_state(state_path=None, sqlite_path=None):
    path = resolve_state_path(sqlite_path, state_path)
    if not os.path.exists(path):
        return default_state()
    try:
        with open(path, 'r', encoding='utf-8') as fh:
            data = json.load(fh)
    except (OSError, ValueError) as exc:
        raise ConfigurationError('Unable to read migration state %s: %s' %
                                 (path, exc))
    return normalize_state(data)


def _write_json_atomic(path, obj):
    path = os.path.abspath(path)
    dirname = os.path.dirname(path) or '.'
    if not os.path.isdir(dirname):
        os.makedirs(dirname, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix='.huey_', suffix='.tmp', dir=dirname)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as fh:
            json.dump(obj, fh, sort_keys=True, separators=(',', ':'))
            fh.write('\n')
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    return path


def save_state(state, state_path=None, sqlite_path=None):
    # Validate before touching the filesystem.
    state = normalize_state(state)
    path = resolve_state_path(sqlite_path, state_path)
    return _write_json_atomic(path, state)


# --- live migrating storage -----------------------------------------------

class MigratingStorage(BaseStorage):
    priority = True

    def __init__(self, name='huey', sqlite_path=None, pg_dsn=None,
                 state_path=None, table_prefix='huey', blocking=True,
                 read_timeout=1, **pg_kwargs):
        BaseStorage.__init__(self, name)
        self.sqlite_path = os.path.abspath(resolve_sqlite_path(sqlite_path))
        self.pg_dsn = (pg_dsn if pg_dsn is not None else
                       os.environ.get('HUEY_PG_DSN'))
        self.state_path = resolve_state_path(self.sqlite_path, state_path)
        self.table_prefix = clean_table_prefix(table_prefix)
        self.blocking = blocking
        self.read_timeout = read_timeout
        self.pg_kwargs = pg_kwargs
        self._lock = threading.RLock()
        self._pg = None
        dirname = os.path.dirname(self.sqlite_path)
        if dirname and not os.path.isdir(dirname):
            os.makedirs(dirname, exist_ok=True)
        self._sqlite = SqliteStorage(name, filename=self.sqlite_path)

    # -- state/backend selection -------------------------------------------
    def _get_state(self):
        return load_state(state_path=self.state_path)

    def _pg_storage(self):
        if self._pg is None:
            with self._lock:
                if self._pg is None:
                    if not self.pg_dsn:
                        raise ConfigurationError(
                            'PostgreSQL DSN is required for the current '
                            'migration state.')
                    self._pg = PostgresStorage(
                        self.name, dsn=self.pg_dsn,
                        table_prefix=self.table_prefix,
                        blocking=self.blocking,
                        read_timeout=self.read_timeout,
                        **self.pg_kwargs)
        return self._pg

    def _read_backend(self):
        read_backend = self._get_state()['read_backend']
        if read_backend == 'sqlite':
            return self._sqlite
        return self._pg_storage()

    def _write_backend(self):
        return self._get_state()['write_backend']

    # -- SQLite legacy/typed key handling ----------------------------------
    def _sqlite_peek(self, key):
        value = self._sqlite.peek_data(key)
        if value is EmptyData:
            value = self._sqlite.peek_data(key.encode('utf8'))
        return value

    def _sqlite_pop(self, key):
        value = self._sqlite.pop_data(key)
        if value is EmptyData:
            value = self._sqlite.pop_data(key.encode('utf8'))
        return value

    def _sqlite_has(self, key):
        if self._sqlite.has_data_for_key(key):
            return True
        return self._sqlite.has_data_for_key(key.encode('utf8'))

    def _sqlite_prepare_key(self, key, table):
        # SQLite stores some legacy keys as BLOBs while PostgreSQL uses text.
        # Normalize an existing BLOB row to text before reading/writing so
        # both databases agree row-for-row.
        key_bytes = key.encode('utf8')
        sqlite = self._sqlite
        with sqlite.db(commit=True) as curs:
            curs.execute('select 1 from %s where queue = ? and key = ?' %
                         table, (self.name, key_bytes))
            has_blob = curs.fetchone() is not None
            curs.execute('select 1 from %s where queue = ? and key = ?' %
                         table, (self.name, key))
            has_text = curs.fetchone() is not None
            if has_blob:
                if has_text:
                    curs.execute('delete from %s where queue = ? '
                                 'and key = ?' % table,
                                 (self.name, key_bytes))
                else:
                    curs.execute('update %s set key = ? where queue = ? '
                                 'and key = ?' % table,
                                 (key, self.name, key_bytes))

    def _sqlite_prepare_kv(self, key):
        self._sqlite_prepare_key(key, 'kv')

    def _sqlite_prepare_counter(self, key):
        self._sqlite_prepare_key(key, 'counter')

    def _compare(self, operation, sqlite_value, pg_value):
        def norm(value):
            if isinstance(value, EmptyData):
                return EmptyData
            if isinstance(value, (bytes, bytearray, memoryview)):
                return to_bytes(value)
            if isinstance(value, (list, tuple)):
                return [norm(item) for item in value]
            return value
        a, b = norm(sqlite_value), norm(pg_value)
        if a != b:
            raise ConfigurationError(
                'Dual-write mismatch during %s: sqlite=%r, postgres=%r' %
                (operation, a, b))
        return a

    # -- read (GET-like) operations -----------------------------------------
    def queue_size(self):
        return self._read_backend().queue_size()

    def enqueued_items(self, limit=None):
        return self._read_backend().enqueued_items(limit)

    def schedule_size(self):
        return self._read_backend().schedule_size()

    def scheduled_items(self, limit=None):
        return self._read_backend().scheduled_items(limit)

    def peek_data(self, key):
        key = key_text(key)
        backend = self._read_backend()
        if backend is self._sqlite:
            return self._sqlite_peek(key)
        return backend.peek_data(key)

    def peek_many(self, keys):
        original = list(keys)
        text_keys = [key_text(k) for k in original]
        backend = self._read_backend()
        if backend is self._sqlite:
            values = [self._sqlite_peek(k) for k in text_keys]
        else:
            result = backend.peek_many(text_keys)
            values = list(result)
        return PeekManyResult(original, values)

    def has_data_for_key(self, key):
        key = key_text(key)
        backend = self._read_backend()
        if backend is self._sqlite:
            return self._sqlite_has(key)
        return backend.has_data_for_key(key)

    def result_store_size(self):
        return self._read_backend().result_store_size()

    def result_items(self):
        return self._read_backend().result_items()

    def wait_result(self, key, timeout=None, backoff=1.15, max_delay=1.0):
        deadline = None if timeout is None else time.monotonic() + timeout
        delay = 0.05
        while True:
            if self.has_data_for_key(key):
                return True
            if deadline is not None and time.monotonic() >= deadline:
                return False
            time.sleep(min(delay, max_delay))
            delay *= backoff

    # -- mutations ----------------------------------------------------------
    def enqueue(self, data, priority=None):
        write = self._write_backend()
        if write == 'sqlite':
            with self._lock:
                self._sqlite.enqueue(data, priority)
        elif write == 'postgres':
            with self._lock:
                self._pg_storage().enqueue(data, priority)
        else:
            with self._lock:
                self._dual_enqueue(data, priority)

    def _dual_enqueue(self, data, priority=None):
        data = to_bytes(data)
        priority = 0 if priority is None else priority
        sqlite = self._sqlite
        pg = self._pg_storage()
        p = pg.table_prefix
        with sqlite.db(commit=False) as curs:
            curs.execute('select coalesce(max(id), 0) + 1 from task')
            sqlite_next = int(curs.fetchone()[0])
        with pg.db(commit=False) as curs:
            curs.execute('select nextval(%s)', ('%s_task_id_seq' % p,))
            seq_candidate = int(curs.fetchone()[0])
            curs.execute('select coalesce(max(id), 0) + 1 from %s_task' % p)
            pg_next = int(curs.fetchone()[0])
        new_id = max(sqlite_next, seq_candidate, pg_next)
        with sqlite.db(commit=True) as curs:
            curs.execute(
                'insert into task (id, queue, data, priority) '
                'values (?, ?, ?, ?)',
                (new_id, self.name, sqlite.to_blob(data), priority))
        with pg.db(commit=True) as curs:
            curs.execute(
                'insert into %s_task (id, queue, data, priority) '
                'values (%%s, %%s, %%s, %%s)' % p,
                (new_id, self.name, data, priority))
            curs.execute('select setval(%s, %s, true)',
                         ('%s_task_id_seq' % p, new_id))
            curs.execute('select pg_notify(%s, %s)',
                         (pg._channel_name(), ''))

    def add_to_schedule(self, data, ts):
        write = self._write_backend()
        if write == 'sqlite':
            with self._lock:
                self._sqlite.add_to_schedule(data, ts)
        elif write == 'postgres':
            with self._lock:
                self._pg_storage().add_to_schedule(data, ts)
        else:
            with self._lock:
                self._dual_add_to_schedule(data, ts)

    def _dual_add_to_schedule(self, data, ts):
        data = to_bytes(data)
        timestamp = ts.timestamp()
        sqlite = self._sqlite
        pg = self._pg_storage()
        p = pg.table_prefix
        with sqlite.db(commit=False) as curs:
            curs.execute('select coalesce(max(id), 0) + 1 from schedule')
            sqlite_next = int(curs.fetchone()[0])
        with pg.db(commit=False) as curs:
            curs.execute('select nextval(%s)', ('%s_schedule_id_seq' % p,))
            seq_candidate = int(curs.fetchone()[0])
            curs.execute('select coalesce(max(id), 0) + 1 from '
                         '%s_schedule' % p)
            pg_next = int(curs.fetchone()[0])
        new_id = max(sqlite_next, seq_candidate, pg_next)
        with sqlite.db(commit=True) as curs:
            curs.execute(
                'insert into schedule (id, queue, data, timestamp) '
                'values (?, ?, ?, ?)',
                (new_id, self.name, sqlite.to_blob(data), timestamp))
        with pg.db(commit=True) as curs:
            curs.execute(
                'insert into %s_schedule (id, queue, data, timestamp) '
                'values (%%s, %%s, %%s, %%s)' % p,
                (new_id, self.name, data, timestamp))
            curs.execute('select setval(%s, %s, true)',
                         ('%s_schedule_id_seq' % p, new_id))

    def put_data(self, key, value, is_result=False):
        key = key_text(key)
        value = to_bytes(value)
        write = self._write_backend()
        if write == 'sqlite':
            with self._lock:
                self._sqlite_prepare_kv(key)
                self._sqlite.put_data(key, value, is_result=is_result)
        elif write == 'postgres':
            with self._lock:
                self._pg_storage().put_data(key, value, is_result=is_result)
        else:
            with self._lock:
                self._sqlite_prepare_kv(key)
                self._sqlite.put_data(key, value, is_result=is_result)
                self._pg_storage().put_data(key, value, is_result=is_result)

    def pop_data(self, key):
        key = key_text(key)
        write = self._write_backend()
        if write == 'sqlite':
            with self._lock:
                self._sqlite_prepare_kv(key)
                return self._sqlite.pop_data(key)
        if write == 'postgres':
            with self._lock:
                return self._pg_storage().pop_data(key)
        with self._lock:
            self._sqlite_prepare_kv(key)
            sqlite_value = self._sqlite.pop_data(key)
            pg_value = self._pg_storage().pop_data(key)
        return self._compare('pop_data', sqlite_value, pg_value)

    def delete_data(self, key):
        key = key_text(key)
        write = self._write_backend()
        if write == 'sqlite':
            with self._lock:
                self._sqlite_prepare_kv(key)
                return self._sqlite.delete_data(key)
        if write == 'postgres':
            with self._lock:
                return self._pg_storage().delete_data(key)
        with self._lock:
            self._sqlite_prepare_kv(key)
            sqlite_value = self._sqlite.delete_data(key)
            pg_value = self._pg_storage().delete_data(key)
        return self._compare('delete_data', sqlite_value, pg_value)

    def put_if_empty(self, key, value):
        key = key_text(key)
        value = to_bytes(value)
        write = self._write_backend()
        if write == 'sqlite':
            with self._lock:
                self._sqlite_prepare_kv(key)
                return self._sqlite.put_if_empty(key, value)
        if write == 'postgres':
            with self._lock:
                return self._pg_storage().put_if_empty(key, value)
        with self._lock:
            self._sqlite_prepare_kv(key)
            sqlite_value = self._sqlite.put_if_empty(key, value)
            pg_value = self._pg_storage().put_if_empty(key, value)
        return self._compare('put_if_empty', sqlite_value, pg_value)

    def dequeue(self):
        write = self._write_backend()
        if write == 'sqlite':
            with self._lock:
                return self._sqlite.dequeue()
        if write == 'postgres':
            with self._lock:
                pg = self._pg_storage()
            return pg.dequeue()
        # Dual write: dequeue from both sides and compare.
        listener = None
        deadline = None
        while True:
            with self._lock:
                sqlite_value = self._sqlite.dequeue()
                pg = self._pg_storage()
                pg_value = pg._dequeue_once()
            if sqlite_value is not None or pg_value is not None:
                return self._compare('dequeue', sqlite_value, pg_value)
            if not self.blocking:
                return None
            if listener is None:
                timeout = (0 if self.read_timeout is None else
                           max(0.0, float(self.read_timeout)))
                if timeout <= 0:
                    return None
                listener = pg._get_listener()
                deadline = time.monotonic() + timeout
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return None
            notified = pg._wait_notify(listener, remaining)
            if not notified and time.monotonic() >= deadline:
                return None

    def read_schedule(self, ts):
        write = self._write_backend()
        if write == 'sqlite':
            with self._lock:
                return self._sqlite.read_schedule(ts)
        if write == 'postgres':
            with self._lock:
                return self._pg_storage().read_schedule(ts)
        with self._lock:
            sqlite_items = self._sqlite.read_schedule(ts)
            pg_items = self._pg_storage().read_schedule(ts)
        normalized_sqlite = sorted(to_bytes(x) for x in sqlite_items)
        normalized_pg = sorted(to_bytes(x) for x in pg_items)
        if normalized_sqlite != normalized_pg:
            raise ConfigurationError(
                'Dual-write mismatch during read_schedule: sqlite=%r, '
                'postgres=%r' % (sqlite_items, pg_items))
        return pg_items

    def incr(self, key, amount=1):
        key = key_text(key)
        write = self._write_backend()
        if write == 'sqlite':
            with self._lock:
                self._sqlite_prepare_counter(key)
                return self._sqlite.incr(key, amount)
        if write == 'postgres':
            with self._lock:
                return self._pg_storage().incr(key, amount)
        with self._lock:
            self._sqlite_prepare_counter(key)
            sqlite_value = self._sqlite.incr(key, amount)
            pg_value = self._pg_storage().incr(key, amount)
        return self._compare('incr', sqlite_value, pg_value)

    def delete_counter(self, key):
        key = key_text(key)
        write = self._write_backend()
        if write == 'sqlite':
            with self._lock:
                self._sqlite_prepare_counter(key)
                self._sqlite.delete_counter(key)
        elif write == 'postgres':
            with self._lock:
                self._pg_storage().delete_counter(key)
        else:
            with self._lock:
                self._sqlite_prepare_counter(key)
                self._sqlite.delete_counter(key)
                self._pg_storage().delete_counter(key)

    def _flush(self, method):
        write = self._write_backend()
        with self._lock:
            if write in ('sqlite', 'dual'):
                getattr(self._sqlite, method)()
            if write in ('postgres', 'dual'):
                getattr(self._pg_storage(), method)()

    def flush_queue(self):
        self._flush('flush_queue')

    def flush_schedule(self):
        self._flush('flush_schedule')

    def flush_results(self):
        self._flush('flush_results')

    def flush_counters(self):
        self._flush('flush_counters')

    def flush_all(self):
        write = self._write_backend()
        with self._lock:
            if write in ('sqlite', 'dual'):
                self._sqlite.flush_all()
            if write in ('postgres', 'dual'):
                self._pg_storage().flush_all()

    def close(self):
        closed = False
        with self._lock:
            try:
                closed = bool(self._sqlite.close()) or closed
            except Exception:
                pass
            if self._pg is not None:
                try:
                    closed = bool(self._pg.close()) or closed
                except Exception:
                    pass
                self._pg = None
        return closed


def open_storage(name='huey', sqlite_path=None, pg_dsn=None, state_path=None,
                 table_prefix='huey', blocking=True, read_timeout=1,
                 **pg_kwargs):
    """Return a live storage that follows the migration state file."""
    if state_path is None:
        state_path = pg_kwargs.pop('state', None)
    else:
        pg_kwargs.pop('state', None)
    sqlite_path = resolve_sqlite_path(sqlite_path)
    if pg_dsn is None:
        pg_dsn = os.environ.get('HUEY_PG_DSN')
    return MigratingStorage(
        name=name, sqlite_path=sqlite_path, pg_dsn=pg_dsn,
        state_path=state_path, table_prefix=table_prefix,
        blocking=blocking, read_timeout=read_timeout, **pg_kwargs)


# --- backfill -------------------------------------------------------------

def _as_text(value):
    if isinstance(value, str):
        return value
    if isinstance(value, (bytes, bytearray, memoryview)):
        if isinstance(value, memoryview):
            value = value.tobytes()
        elif isinstance(value, bytearray):
            value = bytes(value)
        return value.decode('utf8')
    return str(value)


def _sqlite_row_for_pg(table, row):
    if table == 'task':
        return (int(row[0]), _as_text(row[1]), to_bytes(row[2]),
                float(row[3]))
    if table == 'schedule':
        return (int(row[0]), _as_text(row[1]), to_bytes(row[2]),
                float(row[3]))
    if table == 'kv':
        return (_as_text(row[0]), _as_text(row[1]), to_bytes(row[2]))
    if table == 'counter':
        return (_as_text(row[0]), _as_text(row[1]), int(row[2]))
    raise ValueError('unknown table %r' % table)


def _sqlite_select(table):
    if table == 'task':
        return 'select id, queue, data, priority from task'
    if table == 'schedule':
        return 'select id, queue, data, timestamp from schedule'
    if table == 'kv':
        return 'select queue, key, value from kv'
    if table == 'counter':
        return 'select queue, key, value from counter'
    raise ValueError('unknown table %r' % table)


def digest_rows(table, rows):
    objects = []
    if table == 'task':
        for id_, queue, data, priority in rows:
            objects.append({
                'id': int(id_), 'queue': _as_text(queue),
                'data': to_bytes(data).hex(),
                'priority': float(priority)})
        objects.sort(key=lambda o: o['id'])
    elif table == 'schedule':
        for id_, queue, data, timestamp in rows:
            objects.append({
                'id': int(id_), 'queue': _as_text(queue),
                'data': to_bytes(data).hex(),
                'timestamp': float(timestamp)})
        objects.sort(key=lambda o: o['id'])
    elif table == 'kv':
        for queue, key, value in rows:
            objects.append({
                'queue': _as_text(queue), 'key': _as_text(key),
                'value': to_bytes(value).hex()})
        objects.sort(key=lambda o: (o['queue'], o['key']))
    elif table == 'counter':
        for queue, key, value in rows:
            objects.append({
                'queue': _as_text(queue), 'key': _as_text(key),
                'value': int(value)})
        objects.sort(key=lambda o: (o['queue'], o['key']))
    else:
        raise ValueError('unknown table %r' % table)
    lines = [json.dumps(obj, sort_keys=True, separators=(',', ':'),
                        ensure_ascii=False) for obj in objects]
    payload = '\n'.join(lines)
    if lines:
        payload += '\n'
    return hashlib.sha256(payload.encode('utf-8')).hexdigest()


def _pg_select(table, prefix):
    if table == 'task':
        return 'select id, queue, data, priority from %s_task' % prefix
    if table == 'schedule':
        return 'select id, queue, data, timestamp from %s_schedule' % prefix
    if table == 'kv':
        return 'select queue, key, value from %s_kv' % prefix
    if table == 'counter':
        return 'select queue, key, value from %s_counter' % prefix
    raise ValueError('unknown table %r' % table)


def _connect_sqlite_readonly(path):
    # Prefer a read-only URI so the source database is never modified. Some
    # WAL databases require write access for their sidecar files; fall back
    # to a normal connection (we only ever SELECT from it).
    try:
        uri = pathlib.Path(path).as_uri() + '?mode=ro'
        conn = sqlite3.connect(uri, uri=True)
        conn.execute('select 1').fetchone()
        return conn
    except sqlite3.Error:
        conn = sqlite3.connect(path)
        return conn


def _advance_sequence(curs, sequence, table):
    curs.execute('select coalesce(max(id), 0) from %s' % table)
    max_id = int(curs.fetchone()[0])
    if max_id <= 0:
        return
    curs.execute('select last_value, is_called from %s' % sequence)
    last_value, is_called = curs.fetchone()
    if (not is_called) or int(last_value) < max_id:
        curs.execute('select setval(%s, %s, true)', (sequence, max_id))


def run_backfill(sqlite_path=None, pg_dsn=None, table_prefix=None,
                 report_path=None):
    """Backfill SQLite into PostgreSQL, returning (exit_code, report)."""
    sqlite_path = resolve_sqlite_path(sqlite_path)
    sqlite_abs = os.path.abspath(sqlite_path)
    if not os.path.isfile(sqlite_abs):
        raise ConfigurationError('SQLite database not found: %s' %
                                 sqlite_abs)
    if pg_dsn is None:
        pg_dsn = os.environ.get('HUEY_PG_DSN')
    if not pg_dsn:
        raise ConfigurationError(
            'PostgreSQL DSN is required for backfill ('
            'pass --pg-dsn or set HUEY_PG_DSN).')
    if psycopg is None:
        raise ConfigurationError('"psycopg" python module not found, cannot '
                                 'run backfill.')
    if table_prefix is None:
        table_prefix = os.environ.get('HUEY_TABLE_PREFIX') or 'huey'
    prefix = clean_table_prefix(table_prefix)
    if report_path is None:
        report_path = os.environ.get('HUEY_BACKFILL_REPORT')
    if not report_path:
        report_path = os.path.join(os.path.dirname(sqlite_abs),
                                   'huey_backfill_report.json')
    report_path = os.path.abspath(report_path)

    sqlite_conn = _connect_sqlite_readonly(sqlite_abs)
    pg_conn = None
    source_rows = {}
    target_rows = {}
    before_counts = {}
    try:
        for table in BACKFILL_TABLES:
            source_rows[table] = sqlite_conn.execute(
                _sqlite_select(table)).fetchall()

        pg_conn = psycopg.connect(pg_dsn)
        with pg_conn.cursor() as curs:
            curs.execute('select pg_advisory_xact_lock('
                         'hashtext(%s)::bigint)',
                         (prefix + ':huey_schema',))
            for sql in postgres_table_ddl(prefix):
                curs.execute(sql)
        pg_conn.commit()

        with pg_conn.cursor() as curs:
            for table in BACKFILL_TABLES:
                curs.execute('select count(*) from %s_%s' % (prefix, table))
                before_counts[table] = int(curs.fetchone()[0])
        pg_conn.rollback()

        insert_sql = {
            'task': ('insert into %s_task (id, queue, data, priority) '
                     'values (%%s, %%s, %%s, %%s) '
                     'on conflict (id) do nothing') % prefix,
            'schedule': ('insert into %s_schedule '
                         '(id, queue, data, timestamp) '
                         'values (%%s, %%s, %%s, %%s) '
                         'on conflict (id) do nothing') % prefix,
            'kv': ('insert into %s_kv (queue, key, value) '
                   'values (%%s, %%s, %%s) '
                   'on conflict (queue, key) do nothing') % prefix,
            'counter': ('insert into %s_counter (queue, key, value) '
                        'values (%%s, %%s, %%s) '
                        'on conflict (queue, key) do update set '
                        'value = greatest(%s_counter.value, '
                        'excluded.value)') % (prefix, prefix),
        }
        with pg_conn.cursor() as curs:
            for table in BACKFILL_TABLES:
                rows = [_sqlite_row_for_pg(table, row)
                        for row in source_rows[table]]
                if rows:
                    curs.executemany(insert_sql[table], rows)
            _advance_sequence(curs, '%s_task_id_seq' % prefix,
                              '%s_task' % prefix)
            _advance_sequence(curs, '%s_schedule_id_seq' % prefix,
                              '%s_schedule' % prefix)
        pg_conn.commit()

        with pg_conn.cursor() as curs:
            for table in BACKFILL_TABLES:
                curs.execute(_pg_select(table, prefix))
                target_rows[table] = curs.fetchall()
        pg_conn.rollback()
    finally:
        try:
            sqlite_conn.close()
        except Exception:
            pass
        if pg_conn is not None:
            try:
                pg_conn.close()
            except Exception:
                pass

    tables_report = {}
    all_ok = True
    for table in BACKFILL_TABLES:
        source = source_rows[table]
        target = target_rows[table]
        source_sha = digest_rows(table, source)
        target_sha = digest_rows(table, target)
        ok = (len(source) == len(target) and source_sha == target_sha)
        all_ok = all_ok and ok
        tables_report[table] = {
            'source_count': len(source),
            'target_count': len(target),
            'source_sha256': source_sha,
            'target_sha256': target_sha,
            'inserted_this_run': len(target) - before_counts[table],
            'ok': ok,
        }
    report = {
        'status': 'ok' if all_ok else 'mismatch',
        'sqlite': sqlite_abs,
        'table_prefix': prefix,
        'tables': tables_report,
    }
    _write_json_atomic(report_path, report)
    return (0 if all_ok else 1), report


def backfill(sqlite_path=None, pg_dsn=None, table_prefix=None,
             report_path=None):
    return run_backfill(sqlite_path=sqlite_path, pg_dsn=pg_dsn,
                        table_prefix=table_prefix, report_path=report_path)


# --- cutover/status helpers ----------------------------------------------

def cutover_state(read_backend, write_backend, state_path=None, pg_dsn=None):
    state = normalize_state({'read_backend': read_backend,
                             'write_backend': write_backend})
    if needs_postgres(state):
        if pg_dsn is None:
            pg_dsn = os.environ.get('HUEY_PG_DSN')
        if not pg_dsn:
            raise ConfigurationError(
                'PostgreSQL DSN is required for migration state '
                '%s/%s (pass --pg-dsn or set HUEY_PG_DSN).' %
                (state['read_backend'], state['write_backend']))
    save_state(state, state_path=state_path)
    return state


# --- CLI ------------------------------------------------------------------

def _error(message):
    print(message, file=sys.stderr)
    print(json.dumps({'status': 'error', 'error': message},
                     sort_keys=True), flush=True)
    return 2


def _summary(report):
    tables = {}
    for table, data in report['tables'].items():
        tables[table] = {
            'source_count': data['source_count'],
            'target_count': data['target_count'],
            'inserted_this_run': data['inserted_this_run'],
            'ok': data['ok'],
        }
    return {
        'status': report['status'],
        'sqlite': report['sqlite'],
        'table_prefix': report['table_prefix'],
        'tables': tables,
    }


def _cmd_backfill(args):
    try:
        code, report = run_backfill(
            sqlite_path=args.sqlite, pg_dsn=args.pg_dsn,
            table_prefix=args.table_prefix, report_path=args.report)
    except ConfigurationError as exc:
        return _error(str(exc))
    except Exception as exc:
        return _error('%s: %s' % (type(exc).__name__, exc))
    print(json.dumps(_summary(report), sort_keys=True,
                     separators=(',', ':')), flush=True)
    return code


def _cmd_cutover(args):
    try:
        state = cutover_state(args.read_backend, args.write_backend,
                              state_path=args.state, pg_dsn=args.pg_dsn)
    except ConfigurationError as exc:
        return _error(str(exc))
    print(json.dumps(state, sort_keys=True, separators=(',', ':')),
          flush=True)
    return 0


def _cmd_status(args):
    try:
        state = load_state(state_path=args.state)
    except ConfigurationError as exc:
        return _error(str(exc))
    print(json.dumps(state, sort_keys=True, separators=(',', ':')),
          flush=True)
    return 0


def build_parser():
    parser = argparse.ArgumentParser(
        prog='python -m huey.migration',
        description='Huey SQLite -> PostgreSQL migration tooling.')
    commands = parser.add_subparsers(dest='command')

    backfill_parser = commands.add_parser(
        'backfill', help='Copy SQLite queue data into PostgreSQL.')
    backfill_parser.add_argument('--sqlite', default=None,
                                 help='Path to the SQLite queue database.')
    backfill_parser.add_argument('--pg-dsn', default=None,
                                 help='PostgreSQL DSN.')
    backfill_parser.add_argument('--table-prefix', default=None,
                                 help='PostgreSQL table prefix.')
    backfill_parser.add_argument('--report', default=None,
                                 help='Path for the JSON backfill report.')
    backfill_parser.set_defaults(func=_cmd_backfill)

    cutover_parser = commands.add_parser(
        'cutover', help='Atomically update the migration state file.')
    cutover_parser.add_argument('--read', dest='read_backend',
                                required=True, choices=VALID_READ_BACKENDS)
    cutover_parser.add_argument('--write', dest='write_backend',
                                required=True, choices=VALID_WRITE_BACKENDS)
    cutover_parser.add_argument('--state', default=None,
                                help='Path to the migration state file.')
    cutover_parser.add_argument('--pg-dsn', default=None,
                                help='PostgreSQL DSN (or HUEY_PG_DSN).')
    cutover_parser.set_defaults(func=_cmd_cutover)

    status_parser = commands.add_parser(
        'status', help='Print the current migration state.')
    status_parser.add_argument('--state', default=None,
                               help='Path to the migration state file.')
    status_parser.set_defaults(func=_cmd_status)
    return parser


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)
    func = getattr(args, 'func', None)
    if func is None:
        parser.print_help(sys.stderr)
        return 2
    return func(args)


if __name__ == '__main__':
    sys.exit(main())
