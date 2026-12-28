import sqlite3

from conftest import Case, assert_parity, now


def test_rollback_to_sqlite_preserves_every_row_written_while_dual():
    case = Case("r17").empty_db()
    case.backfill()
    case.cutover("postgres", "dual")
    try:
        storage = case.store(name="app")
        try:
            storage.enqueue(b"a", priority=0)
            storage.enqueue(b"b", priority=5)
            storage.enqueue(b"c", priority=0)
            storage.add_to_schedule(b"s2", now() - __import__("datetime").timedelta(seconds=2))
            storage.add_to_schedule(b"s1", now() - __import__("datetime").timedelta(seconds=1))
            storage.put_data(b"k", b"v", is_result=True)
            storage.incr(b"cnt", 3)
        finally:
            storage.close()
        assert_parity(case.sqlite, case.prefix)
        case.cutover("sqlite", "sqlite")

        conn = sqlite3.connect(case.sqlite)
        try:
            assert conn.execute("pragma integrity_check").fetchone()[0] == "ok"
        finally:
            conn.close()

        rolled = case.store(name="app")
        try:
            assert rolled.peek_data(b"k") == b"v"
            assert rolled.dequeue() == b"b"
            assert rolled.dequeue() == b"a"
            assert rolled.dequeue() == b"c"
            assert rolled.read_schedule(now()) == [b"s2", b"s1"]
            assert rolled.incr(b"cnt") == 4
        finally:
            rolled.close()
        # rollback never deleted the postgres copy
        from conftest import pg_rows
        assert len(pg_rows(case.prefix, "task")) == 3  # rollback only consumed the sqlite copy
        assert len(pg_rows(case.prefix, "kv")) == 1
        case.cutover("postgres", "dual")
        from conftest import sqlite_rows
        assert sqlite_rows(case.sqlite, "kv") == pg_rows(case.prefix, "kv")
    finally:
        pass