import threading
import time

from huey.storage import PostgresStorage

from conftest import PG_DSN, uid


def test_blocking_dequeue_wakes_on_enqueue_and_times_out():
    prefix = uid("b")
    blocking = PostgresStorage(name="blk", dsn=PG_DSN, blocking=True, read_timeout=2.0, table_prefix=prefix)
    other = PostgresStorage(name="blk", dsn=PG_DSN, blocking=False, table_prefix=prefix)
    try:
        outcome = {}

        def waiter():
            start = time.monotonic()
            outcome["data"] = blocking.dequeue()
            outcome["elapsed"] = time.monotonic() - start

        thread = threading.Thread(target=waiter)
        thread.start()
        time.sleep(0.35)
        other.enqueue(b"wake-up", priority=1)
        thread.join(4.0)
        assert not thread.is_alive()
        assert outcome["data"] == b"wake-up"
        assert outcome["elapsed"] < 1.7, outcome

        start = time.monotonic()
        assert blocking.dequeue() is None
        elapsed = time.monotonic() - start
        assert elapsed >= 1.5 and elapsed < 3.5, elapsed
    finally:
        blocking.close()
        other.close()
