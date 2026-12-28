import threading

from huey.storage import PostgresStorage

from conftest import PG_DSN, uid


def test_concurrent_dequeue_threads_deliver_each_task_exactly_once():
    prefix = uid("h")
    total = 600
    producer = PostgresStorage(name="par", dsn=PG_DSN, blocking=False, table_prefix=prefix)
    expected = {("job-%04d" % i).encode() for i in range(total)}
    for i in range(total):
        producer.enqueue(("job-%04d" % i).encode(), priority=i % 7)
    producer.close()

    out: list[bytes] = []
    lock = threading.Lock()

    def worker():
        storage = PostgresStorage(name="par", dsn=PG_DSN, blocking=False, table_prefix=prefix)
        local = []
        try:
            while True:
                item = storage.dequeue()
                if item is None:
                    break
                local.append(item)
        finally:
            storage.close()
            with lock:
                out.extend(local)

    threads = [threading.Thread(target=worker) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(30)
    assert all(not t.is_alive() for t in threads)
    assert len(out) == total and set(out) == expected, (len(out), len(set(out)))
    check = PostgresStorage(name="par", dsn=PG_DSN, blocking=False, table_prefix=prefix)
    assert check.queue_size() == 0
    check.close()
