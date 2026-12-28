from conftest import Case, assert_parity, now


def test_dual_write_with_sqlite_read_keeps_both_databases_identical():
    case = Case("d15").empty_db()
    case.backfill()
    case.cutover("sqlite", "dual")
    storage = case.store(name="app")
    try:
        storage.enqueue(b"dual-1", priority=4)
        storage.enqueue(b"dual-2")
        storage.add_to_schedule(b"sched-1", now())
        storage.put_data(b"res-1", b"val-1", is_result=True)
        assert storage.incr(b"cnt", 3) == 3
        assert storage.put_if_empty(b"lock-1", b"owner") is True
        assert storage.put_if_empty(b"lock-1", b"other") is False
        assert storage.peek_data(b"res-1") == b"val-1"
        assert storage.pop_data(b"res-1") == b"val-1"
        assert storage.dequeue() == b"dual-1"
        assert storage.enqueued_items() == [b"dual-2"]
        assert_parity(case.sqlite, case.prefix)
        assert storage.queue_size() == 1 and storage.schedule_size() == 1
        storage.delete_data(b"res-1")
        storage.flush_all()
        assert_parity(case.sqlite, case.prefix)
    finally:
        storage.close()