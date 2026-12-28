# Huey 3.0.3 → PostgreSQL 16: first-class storage backend + online SQLite migration

## Context

`/app` is the **real open-source Huey task queue** at upstream tag **3.0.3** (https://github.com/coleifer/huey, MIT, `LICENSE` kept in the tree, commit short `98fac4e`). Huey is a lightweight Python task queue with a pluggable storage layer: `huey/storage.py` defines `BaseStorage` and the SQLite/Redis/Memory/File backends; `huey/api.py` defines `Huey` and its storage-specific subclasses; `huey/consumer.py`, `huey/scheduler.py` and the task/result machinery depend on the same storage contract. Existing tests live in `huey/tests/`.

`/app/data/seed_huey.sqlite` is a legacy SQLite queue database produced by running the real 3.0.3 `SqliteStorage` methods (`enqueue`, `add_to_schedule`, `put_data`, `incr`) over synthetic payloads (seed `20261228`, no real user data). It contains two queues (`app`, `reports`) and four tables: `task` (480 rows), `schedule` (120), `kv` (200), `counter` (4). **Never modify this seed file.**

Upstream later added first-class PostgreSQL support (present in the real 3.2.0 release, short `f5af517`). Your job is to deliver that upgrade on this 3.0.3 tree **plus** the production-grade online migration tooling that upstream does not ship. The hidden grader is a 24-check pytest suite; an untouched baseline fails every check because `PostgresStorage`, `PostgresHuey` and `huey.migration` do not exist yet.

## Part A — PostgreSQL storage backend

Add (new code; existing backends must keep working):

1. `PostgresStorage(BaseSqlStorage)` in `huey/storage.py`, exported as `from huey.storage import PostgresStorage`.
   - Constructor: `PostgresStorage(name='huey', dsn=None, connection=None, blocking=True, read_timeout=1, table_prefix='huey', **connection_params)`. `dsn` is a libpq/psycopg DSN; `connection` is an optional zero-arg callable returning a psycopg connection (used instead of `dsn` when given); extra keyword args are passed to `psycopg.connect(dsn, **connection_params)`. Missing `psycopg` raises `ConfigurationError`. `blocking` and `read_timeout` have the same meaning as in other storage backends (Queue consumer checks `storage.blocking`).
   - Tables (created if not exist, using `CREATE TABLE IF NOT EXISTS`): `{p}_task(id bigserial primary key, queue text not null, data bytea not null, priority double precision not null default 0.0)`, `{p}_schedule(id bigserial primary key, queue text not null, data bytea not null, timestamp double precision not null)`, `{p}_kv(queue text not null, key text not null, value bytea not null, primary key(queue, key))`, `{p}_counter(queue text not null, key text not null, value bigint not null default 0, primary key(queue, key))`, where `p` is `table_prefix` sanitized by removing every character other than `[A-Za-z0-9_]` (`zz-!dirty.prefix_1` → `zzdirtyprefix_1`). Indexes: `{p}_task(queue, priority desc, id)` and `{p}_schedule(queue, timestamp)`. **Every row is scoped by `queue = name`** (the `name` argument): two storage objects with different names sharing one database must never see each other's tasks, schedules, kv entries or counters; two prefixes sharing a database are likewise isolated.
   - `enqueue(data, priority=None)`: inserts bytes with `priority or 0`, and signals waiting consumers with `pg_notify` on channel `{p}.q.{name}` (a stable channel name; keep it within PostgreSQL's 63-byte identifier limit). `priority` may be negative; higher priority is processed first, ties in insertion (`id`) order.
   - `dequeue()`: non-blocking atomic removal (`DELETE ... WHERE id = (SELECT id ... ORDER BY priority DESC, id LIMIT 1 FOR UPDATE SKIP LOCKED) RETURNING data` or equivalent), returning `bytes` or `None`. It must be safe for many threads/processes: every enqueued item is returned exactly once. With `blocking=True`, if the first attempt is empty, wait for a `NOTIFY` on the channel (one LISTEN connection per thread/process, fork-safe) up to `read_timeout` seconds, retrying `_dequeue` on notifications; return `None` on timeout.
   - `queue_size()`, `enqueued_items(limit=None)` (ordered by priority desc, id), `flush_queue()`.
   - `add_to_schedule(data, ts)` (store `ts.timestamp()` double), `read_schedule(ts)` (atomically remove and return all rows with `timestamp <= ts.timestamp()` as a list of bytes ordered by `(timestamp, id)`; concurrent readers must not receive the same row twice), `schedule_size()`, `scheduled_items(limit=None)` (ordered by timestamp), `flush_schedule()`.
   - KV/results: `put_data(key, value, is_result=False)` upsert; `peek_data(key)` → bytes or `EmptyData`; `peek_many(keys)`; `pop_data(key)` atomic delete-returning → bytes or `EmptyData`; `delete_data(key)`; `has_data_for_key(key)`; `put_if_empty(key, value)` → `True` only when it inserted (existing value untouched); `result_store_size()`; `result_items()` → `{key: bytes}`; `flush_results()`; `delete_data` removes by `(queue, key)`. Keys may be `bytes` or `str`.
   - Counters: `incr(key, amount=1)` atomically upserts and returns the new integer value, including negative amounts; `delete_counter(key)`; `flush_counters()`.
   - `flush_all()` (queue+schedule+results+counters), `close()` (closes LISTEN/worker connections; safe across fork: do not reuse a connection created by the parent process).
2. `PostgresHuey(Huey)` in `huey/api.py` with `storage_class = PostgresStorage`, exported as `from huey import PostgresHuey`. `PostgresHuey(name=..., dsn=..., table_prefix=..., blocking=...)` passes its keyword arguments to the storage.

Observable guarantees: priority/FIFO ordering; per-queue and per-prefix isolation; concurrent dequeue exact-once across threads **and processes**; concurrent `read_schedule` exact-once; blocking dequeue wakes after an `enqueue` from another connection well before `read_timeout`; empty blocking dequeue returns `None` after about `read_timeout`; sequences keep advancing after a backfill.

## Part B — Online SQLite → PostgreSQL migration tooling

Create `huey/migration.py` (importable as `huey.migration` and runnable as `python -m huey.migration`).

### Backend state

- State file JSON: `{"read_backend": "sqlite"|"postgres", "write_backend": "sqlite"|"dual"|"postgres"}`. Missing file means `sqlite/sqlite`. Path resolution: explicit `state`/`state_path` argument → `$HUEY_STATE_FILE` → `<directory of the sqlite database>/huey_migration_state.json`. State writes must be atomic.
- Allowed pairs only: `sqlite/sqlite` → `sqlite/dual` → `postgres/dual` → `postgres/postgres`. Anything else is invalid (CLI exit 2, state untouched).
- `open_storage(name='huey', sqlite_path=None, pg_dsn=None, state_path=None, table_prefix='huey', blocking=True, read_timeout=1, **pg_kwargs)` returns a **live migrating storage** (a `BaseStorage` subclass) usable as `Huey(name=..., storage_class=open_storage, sqlite_path=..., pg_dsn=..., state_path=..., table_prefix=...)`. Defaults: `sqlite_path` → `$HUEY_SQLITE_PATH` or `data/huey.sqlite`; `pg_dsn` → `$HUEY_PG_DSN`. The state file is re-read on every operation so a cutover applies to an already running Huey/Consumer without recreating it.
- Backend selection: GET-like operations (`queue_size`, `enqueued_items`, `schedule_size`, `scheduled_items`, `peek_data`, `result_store_size`, `result_items`, `has_data_for_key`, `wait_result`) use the **read** backend. Mutations use the **write** backend; in `dual` mode the same mutation is applied to both SQLite (`SqliteStorage` tables `task`/`schedule`/`kv`/`counter`) and PostgreSQL (`PostgresStorage` tables `{p}_*`), in one critical section (thread lock), and both databases must stay **row-for-row identical** — same ids, queue names, payload bytes, priorities/timestamps, kv keys/values and counter values. `dequeue`, `read_schedule`, `pop_data`, `put_if_empty`, `incr` must return the same result from both sides (if the two sides ever disagree, raise `huey.exceptions.ConfigurationError` instead of silently returning one side).
- Dual-write only writes; reads come from the read backend. In `sqlite/dual` a rollback to `sqlite/sqlite` must expose everything written while dual; in `postgres/dual` reads are served by PostgreSQL. `postgres/postgres` is the final cutover: only PostgreSQL is written (SQLite stays frozen), and no rollback is expected for writes made after it.
- Missing DSN while a mode needs PostgreSQL → `ConfigurationError` (CLI `cutover` exits 2 and does not write the state).

### Zero-downtime migration order (required)

The supported production sequence is: `prepare` (create target tables and pre-seed the `task`/`schedule` id sequences to the SQLite maxima) → `cutover --read sqlite --write dual` (start mirroring live writes) → `backfill` (copy historical rows while live dual writes continue) → `cutover --read postgres --write dual` → `cutover --read postgres --write postgres`. `backfill` must therefore work when the target already contains rows written after `prepare`: ids above the SQLite maxima, extra kv keys and counters already incremented.

### `python -m huey.migration prepare [--sqlite PATH] [--pg-dsn DSN] [--table-prefix huey]`

- Creates the PostgreSQL tables if missing and advances `{p}_task_id_seq` / `{p}_schedule_id_seq` to at least `max(id)` of the SQLite `task` / `schedule` tables (never lowering an already higher sequence), without copying rows. Prints a JSON summary `{"status":"ok","table_prefix":...,"sequences":{"task":int,"schedule":int}}`, exit 0; errors exit 2. `--sqlite`, `--pg-dsn`, `--table-prefix` defaults are the same as for `backfill`.

### `python -m huey.migration backfill [--sqlite PATH] [--pg-dsn DSN] [--table-prefix huey] [--report PATH]`

- Defaults: `--sqlite` `$HUEY_SQLITE_PATH`/`data/huey.sqlite`; `--pg-dsn` `$HUEY_PG_DSN`; `--table-prefix` `$HUEY_TABLE_PREFIX` or `huey`; `--report` `$HUEY_BACKFILL_REPORT` or `<sqlite dir>/huey_backfill_report.json`.
- Creates the PostgreSQL tables (same DDL as `PostgresStorage`) if missing, then copies all rows of `task`, `schedule`, `kv`, `counter` from SQLite into `{p}_task`, `{p}_schedule`, `{p}_kv`, `{p}_counter`, **preserving primary keys / ids** and converting only the storage types (`data`/`value` BLOB → bytea, integer → bigint, double → double precision). Existing target rows are kept (`ON CONFLICT DO NOTHING`; for counters only raise the value when the source is greater — a no-op rerun must report `inserted_this_run == 0` for every table).
- After copying, advance the `{p}_task_id_seq` and `{p}_schedule_id_seq` sequences to at least the maximum existing id (when the target sequence is behind) so the next `enqueue`/`add_to_schedule` never collides with migrated ids.
- Verify source vs target per table against the live target (which may be a superset) and write the report JSON:
  `{"status":"ok"|"mismatch","sqlite":<abs path>,"table_prefix":<sanitized prefix>,"tables":{"task":{"source_count":int,"target_count":int,"matched_source_count":int,"extra_target_count":int,"source_sha256":hex,"target_sha256":hex,"inserted_this_run":int,"ok":bool},"schedule":{…},"kv":{…},"counter":{…}}}`.
  `source_count` = rows in SQLite; `target_count` = all rows currently in the PostgreSQL table; `extra_target_count` = target rows whose id (task/schedule) or `(queue,key)` (kv/counter) is not present in the source; `matched_source_count` = source rows present in the target and identical (task/schedule/kv) or whose target value is `>=` the source value (counter). `ok` is true iff `matched_source_count == source_count` and the two digests below are equal. A source key that exists in the target with different content (task/schedule/kv) or a lower counter value is a mismatch (exit 1); **extra target rows are expected under live dual-write and are not a mismatch**.
- Digest definition (tests recompute it independently): columns in table order — task `id, queue, data, priority`; schedule `id, queue, data, timestamp`; kv `queue, key, value`; counter `queue, key, value`. Each row becomes a JSON object `{"id":int,"queue":str,"data":<lowercase hex of the bytes>,"priority":float}`, `{"id":int,"queue":str,"data":hex,"timestamp":float}`, `{"queue":str,"key":str,"value":hex}`, `{"queue":str,"key":str,"value":int}`; serialize with `sort_keys=True`, separators `(",",":")`, `ensure_ascii=False`; sort rows by `id` (task/schedule) or `(queue,key)` (kv/counter); join lines with `\n` plus a trailing `\n` when non-empty; SHA-256 of the UTF-8 bytes (empty table → SHA-256 of empty bytes). `source_sha256` digests all source rows. `target_sha256` digests the source-visible **projection** of the target: target rows restricted to source keys that are matched, with each counter's projected value set to the source value (so live increments above the source value still verify as equal; a lower target value stays lower and fails).
- Exit codes: `0` all tables ok, `1` mismatch (report still written), `2` usage/connection/database error. Print a short JSON summary line to stdout. Running `backfill` twice must leave counts and digests unchanged when no live writes occur, insert 0 rows and exit 0. Existing target rows are never overwritten or deleted, including rows created by live dual-writes.

### `python -m huey.migration cutover --read {sqlite,postgres} --write {sqlite,dual,postgres} [--state PATH] [--pg-dsn DSN]`

- Validates the pair, requires a PostgreSQL DSN for modes that touch PostgreSQL, writes the state atomically to `--state` (else `$HUEY_STATE_FILE` else the default path), prints a JSON line containing the state, exits `0`. Invalid pair or missing DSN: exit `2`, state unchanged. `python -m huey.migration status [--state PATH]` prints the current state JSON (default `sqlite/sqlite` when the file is absent).

## Concurrency, performance and regression invariants

- PostgreSQL-only mode must handle real parallel consumers: 6 consumer threads dequeuing and executing real Huey tasks (240 tasks) each execute every task exactly once and every result is retrievable via `Result.get(timeout=...)`.
- `PostgresStorage` dequeue under 8 threads (600 tasks) and 4 forked processes (400 tasks) must deliver every payload exactly once (no duplicate, no loss); 4 concurrent `read_schedule` calls must partition due schedules without duplication.
- A `backfill` invoked while another thread keeps issuing dual writes through `open_storage` must exit 0, leave historical rows verbatim, preserve every live row (ids above the seed maxima) and converge to row-for-row parity after a quiet follow-up run.
- Throughput budgets (container, deliberately generous to tolerate heavily loaded shared hosts): backfill of 4000 pending tasks + 800 scheduled + 1200 kv + 1 counter < 240 s; enqueue 2000 tasks < 240 s; dequeue 6000 tasks < 240 s. The point is to avoid per-row full scans / N+1 quadratic behaviour, not to benchmark the host.
- Do not break existing `SqliteStorage` / `MemoryStorage` / `Huey` behaviour (upstream semantics: priority ordering where supported, FIFO, schedule, results, counters, flush methods, `PostgresHuey`/`SqliteHuey`/`MemoryHuey` subclass relationships).

## Environment and grading

- `/app` is your editable workspace. `HUEY_PG_DSN=postgresql://memberhub@db:5432/memberhub` and `HUEY_SQLITE_PATH=/app/data/seed_huey.sqlite` are provided at grading time; PostgreSQL 16 is reachable at host `db`. The grader runs `bash /tests/test.sh` (pytest, 24 checks) in a clean container with a fresh PostgreSQL volume and a read-only `/tests`; it needs no internet.
- Self-check: `docker compose -f task/environment/docker-compose.yaml up -d --wait` starts only PostgreSQL; run code with the image (`docker compose ... run --rm --no-deps --entrypoint bash verifier`) or any Python 3.11 with `psycopg[binary]==3.2.3` and `pytest==8.3.4`.
- Do not modify `/app/data/seed_huey.sqlite`. Do not add real data, credentials or third-party code; keep the existing MIT `LICENSE` and attribution to upstream Huey/Charles Leifer. The reference solution is MIT as well.

## Deliverables checklist

- `huey/storage.py`: `PostgresStorage` (full BaseStorage contract, queue/prefix isolation, LISTEN/NOTIFY blocking dequeue, `FOR UPDATE SKIP LOCKED`, fork-safe connections).
- `huey/api.py`: `PostgresHuey`; `huey/__init__.py`: export `PostgresHuey`.
- `huey/migration.py`: `open_storage`/migrating storage, `backfill`, state/cutover CLI (`backfill`, `cutover`, `status`).
- Existing Huey modules/backends/tests stay functional.