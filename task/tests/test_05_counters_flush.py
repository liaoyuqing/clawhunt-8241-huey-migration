from huey.storage import PostgresStorage

from conftest import PG_DSN, uid


def test_counters_are_atomic_per_queue_and_flush_methods_work():
    prefix = uid("c")
    a = PostgresStorage(name="qa", dsn=PG_DSN, blocking=False, table_prefix=prefix)
    b = PostgresStorage(name="qb", dsn=PG_DSN, blocking=False, table_prefix=prefix)
    try:
        assert a.incr(b"hit") == 1
        assert a.incr(b"hit", 5) == 6
        assert a.incr(b"hit", -2) == 4
        assert b.incr(b"hit") == 1  # separate queue
        a.delete_counter(b"hit")
        assert a.incr(b"hit") == 1
        assert b.incr(b"hit", 0) == 1
        b.flush_counters()
        assert b.incr(b"hit") == 1

        a.enqueue(b"t1")
        a.add_to_schedule(b"s1", __import__("datetime").datetime.now(__import__("datetime").timezone.utc))
        a.put_data(b"k", b"v")
        a.flush_queue()
        assert a.queue_size() == 0 and a.schedule_size() == 1 and a.result_store_size() == 1
        a.flush_schedule()
        assert a.schedule_size() == 0
        a.enqueue(b"t2")
        a.flush_all()
        assert a.queue_size() == 0 and a.schedule_size() == 0 and a.result_store_size() == 0
        assert a.incr(b"hit") == 1  # counters were flushed too
    finally:
        a.close()
        b.close()
