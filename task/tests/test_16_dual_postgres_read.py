from conftest import Case, assert_parity, pg_scalar, now


def test_dual_write_with_postgres_read_serves_and_mirrors_values():
    case = Case("d16").empty_db()
    case.backfill()
    case.cutover("postgres", "dual")
    storage = case.store(name="app")
    try:
        storage.enqueue(b"pg-read-1", priority=2)
        storage.add_to_schedule(b"sched-pg", now())
        assert storage.put_if_empty(b"k", b"v1") is True
        assert storage.incr(b"hits", 2) == 2
        assert storage.peek_data(b"k") == b"v1"
        # the value is visible in the postgres table that reads are served from
        assert pg_scalar("select convert_from(value, 'UTF8') from %s_kv where queue='app' and key='k'" % case.prefix) == "v1"
        assert_parity(case.sqlite, case.prefix)
        assert storage.dequeue() == b"pg-read-1"
        assert_parity(case.sqlite, case.prefix)
        assert storage.pop_data(b"k") == b"v1"
        assert storage.incr(b"hits", 3) == 5
        assert storage.delete_counter(b"hits") is None
        assert_parity(case.sqlite, case.prefix)
    finally:
        storage.close()
