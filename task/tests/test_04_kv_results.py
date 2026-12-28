from huey.constants import EmptyData
from huey.storage import PostgresStorage

from conftest import PG_DSN, uid


def test_kv_results_put_peek_pop_and_put_if_empty():
    storage = PostgresStorage(name="kv", dsn=PG_DSN, blocking=False, table_prefix=uid("k"))
    try:
        assert storage.peek_data(b"missing") is EmptyData
        assert storage.pop_data(b"missing") is EmptyData
        storage.put_data(b"r1", b"v1", is_result=True)
        assert storage.peek_data(b"r1") == b"v1"
        assert storage.has_data_for_key(b"r1") is True
        assert storage.result_store_size() == 1
        storage.put_data(b"r1", b"v2", is_result=True)
        assert storage.peek_data(b"r1") == b"v2"
        assert {(k.decode() if isinstance(k, bytes) else k): v for k, v in storage.result_items().items()} == {"r1": b"v2"}

        assert storage.put_if_empty(b"lock", b"owner1") is True
        assert storage.put_if_empty(b"lock", b"owner2") is False
        assert storage.peek_data(b"lock") == b"owner1"
        assert storage.pop_data(b"lock") == b"owner1"
        assert storage.has_data_for_key(b"lock") is False

        storage.delete_data(b"r1")
        assert storage.result_store_size() == 0
        storage.put_data(b"a", b"1", is_result=True)
        storage.put_data(b"b", b"2")
        assert storage.result_store_size() == 2
        storage.flush_results()
        assert storage.result_store_size() == 0
    finally:
        storage.close()