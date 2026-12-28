import time

from huey.storage import PostgresStorage, SqliteStorage

from conftest import Case, PG_DSN, SEED_COUNTS


def test_bulk_backfill_and_large_queue_throughput():
    case = Case("perf").empty_db()
    sqlite = SqliteStorage(name="app", filename=case.sqlite)
    try:
        for i in range(4000):
            sqlite.enqueue(("bulk-%05d" % i).encode(), priority=i % 5)
        for i in range(800):
            sqlite.add_to_schedule(("sched-%04d" % i).encode(),
                                   __import__("datetime").datetime(2026, 12, 28, 12, 0,
                                                                         tzinfo=__import__("datetime").timezone.utc))
        for i in range(1200):
            sqlite.put_data(("key-%04d" % i).encode(), ("value-%04d" % i).encode())
        sqlite.incr(b"bulk-counter", 77)
    finally:
        sqlite.close()

    started = time.monotonic()
    case.backfill()
    backfill_elapsed = time.monotonic() - started
    assert backfill_elapsed < 240.0, backfill_elapsed
    report = case.report_json()
    assert report["status"] == "ok"
    assert report["tables"]["task"]["target_count"] == 4000
    assert report["tables"]["schedule"]["target_count"] == 800
    assert report["tables"]["kv"]["target_count"] == 1200
    assert report["tables"]["counter"]["target_count"] == 1

    storage = PostgresStorage(name="app", dsn=PG_DSN, blocking=False, table_prefix=case.prefix)
    try:
        started = time.monotonic()
        for i in range(2000):
            storage.enqueue(("extra-%05d" % i).encode())
        enqueue_elapsed = time.monotonic() - started
        assert storage.queue_size() == 6000
        started = time.monotonic()
        pulled = 0
        while True:
            item = storage.dequeue()
            if item is None:
                break
            pulled += 1
        dequeue_elapsed = time.monotonic() - started
        assert pulled == 6000 and storage.queue_size() == 0
        assert enqueue_elapsed < 240.0, enqueue_elapsed
        assert dequeue_elapsed < 240.0, dequeue_elapsed
    finally:
        storage.close()