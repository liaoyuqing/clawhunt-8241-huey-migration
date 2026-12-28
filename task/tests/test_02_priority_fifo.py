from huey.storage import PostgresStorage

from conftest import PG_DSN, uid


def test_priority_queue_ordering_and_items_limit():
    storage = PostgresStorage(name="pq", dsn=PG_DSN, blocking=False, table_prefix=uid("p"))
    try:
        storage.enqueue(b"a", priority=0)
        storage.enqueue(b"b", priority=5)
        storage.enqueue(b"c", priority=5)
        storage.enqueue(b"d", priority=-2)
        storage.enqueue(b"e", priority=10)
        assert storage.queue_size() == 5
        assert storage.enqueued_items() == [b"e", b"b", b"c", b"a", b"d"]
        assert storage.enqueued_items(2) == [b"e", b"b"]
        assert [storage.dequeue() for _ in range(5)] == [b"e", b"b", b"c", b"a", b"d"]
        assert storage.dequeue() is None and storage.queue_size() == 0
    finally:
        storage.close()
