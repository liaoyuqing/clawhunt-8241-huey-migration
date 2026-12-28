from huey.storage import PostgresStorage

from conftest import PG_DSN, now, uid


def test_schedule_add_list_read_and_flush():
    storage = PostgresStorage(name="sch", dsn=PG_DSN, blocking=False, table_prefix=uid("s"))
    base = now()
    try:
        storage.add_to_schedule(b"s1", base + __import__("datetime").timedelta(seconds=10))
        storage.add_to_schedule(b"s2", base + __import__("datetime").timedelta(seconds=5))
        storage.add_to_schedule(b"s3", base + __import__("datetime").timedelta(seconds=20))
        storage.add_to_schedule(b"s4", base - __import__("datetime").timedelta(seconds=30))
        assert storage.scheduled_items() == [b"s4", b"s2", b"s1", b"s3"]
        assert storage.scheduled_items(2) == [b"s4", b"s2"]
        assert storage.schedule_size() == 4

        due = storage.read_schedule(base + __import__("datetime").timedelta(seconds=10))
        assert due == [b"s4", b"s2", b"s1"]
        assert storage.schedule_size() == 1
        assert storage.read_schedule(base + __import__("datetime").timedelta(seconds=20)) == [b"s3"]
        assert storage.read_schedule(base + __import__("datetime").timedelta(seconds=30)) == []

        storage.add_to_schedule(b"x", base)
        storage.flush_schedule()
        assert storage.schedule_size() == 0
    finally:
        storage.close()
