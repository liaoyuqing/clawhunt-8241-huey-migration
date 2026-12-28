import threading
from datetime import timedelta

from huey.storage import PostgresStorage

from conftest import PG_DSN, now, uid


def test_concurrent_read_schedule_returns_due_tasks_exactly_once():
    prefix = uid("r")
    base = now()
    producer = PostgresStorage(name="rs", dsn=PG_DSN, blocking=False, table_prefix=prefix)
    due = {("due-%03d" % i).encode() for i in range(100)}
    for i in range(100):
        producer.add_to_schedule(("due-%03d" % i).encode(), base - timedelta(seconds=100 - i))
    for i in range(20):
        producer.add_to_schedule(("later-%03d" % i).encode(), base + timedelta(minutes=10 + i))
    producer.close()

    collected: list[bytes] = []
    lock = threading.Lock()

    def worker():
        storage = PostgresStorage(name="rs", dsn=PG_DSN, blocking=False, table_prefix=prefix)
        try:
            items = storage.read_schedule(base)
        finally:
            storage.close()
        with lock:
            collected.extend(items)

    threads = [threading.Thread(target=worker) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(30)
    assert len(collected) == len(due) and set(collected) == due
    checker = PostgresStorage(name="rs", dsn=PG_DSN, blocking=False, table_prefix=prefix)
    assert checker.schedule_size() == 20
    checker.close()
