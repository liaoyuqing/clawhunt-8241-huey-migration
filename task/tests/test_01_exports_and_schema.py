import psycopg

from conftest import PG_DSN, uid


def test_postgres_huey_exports_schema_and_basic_task_roundtrip():
    from huey import Huey, PostgresHuey
    from huey.api import PostgresHuey as ApiPostgresHuey
    from huey.storage import PostgresStorage

    assert PostgresHuey is ApiPostgresHuey and issubclass(PostgresHuey, Huey)
    prefix = uid("x")
    huey = PostgresHuey(name="q1", dsn=PG_DSN, table_prefix=prefix)
    assert isinstance(huey.storage, PostgresStorage)

    @huey.task()
    def add(a, b):
        return a + b

    result = add(2, 3)
    assert huey.storage.queue_size() == 1
    task = huey.dequeue()
    assert task is not None
    assert huey.execute(task) == 5
    assert result.get(timeout=5) == 5
    huey.storage.close()

    with psycopg.connect(PG_DSN, autocommit=True) as conn:
        names = {r[0] for r in conn.execute(
            "select tablename from pg_tables where schemaname='public' and tablename like %s",
            (prefix + "_%",))}
    assert {prefix + "_task", prefix + "_schedule", prefix + "_kv", prefix + "_counter"} <= names
    _existing_storages_regression()

def _existing_storages_regression():
    import sqlite3
    from datetime import datetime, timezone
    from huey import Huey, MemoryHuey, PostgresHuey, SqliteHuey
    from huey.storage import MemoryStorage, SqliteStorage

    assert issubclass(PostgresHuey, Huey)
    assert issubclass(SqliteHuey, Huey) and issubclass(MemoryHuey, Huey)
    sqlite = SqliteStorage(name="reg", filename="/tmp/%s.sqlite" % uid("rg"))
    memory = MemoryStorage(name="reg")
    try:
        for storage in (sqlite, memory):
            storage.enqueue(b"one")
            storage.enqueue(b"two")
            assert storage.queue_size() == 2
            assert storage.enqueued_items() == [b"one", b"two"]
            assert storage.dequeue() == b"one"
            assert storage.dequeue() == b"two"
            assert storage.dequeue() is None
            ts = datetime(2026, 12, 28, 12, 0, tzinfo=timezone.utc)
            storage.add_to_schedule(b"later", ts)
            assert storage.schedule_size() == 1
            assert storage.read_schedule(ts) == [b"later"]
            storage.put_data(b"k", b"v", is_result=True)
            assert storage.peek_data(b"k") == b"v" and storage.pop_data(b"k") == b"v"
            assert storage.incr(b"c", 2) == 2 and storage.incr(b"c") == 3
            storage.flush_all()
            assert storage.queue_size() == 0 and storage.schedule_size() == 0
    finally:
        sqlite.close()

    pg = __import__("huey.storage", fromlist=["PostgresStorage"]).PostgresStorage(
        name="reg", dsn=PG_DSN, blocking=False, table_prefix=uid("rp"))
    try:
        pg.enqueue(b"pg")
        assert pg.dequeue() == b"pg"
    finally:
        pg.close()