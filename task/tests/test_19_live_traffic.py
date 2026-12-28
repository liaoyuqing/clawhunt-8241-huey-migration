from huey import Huey
from huey.migration import open_storage

from conftest import Case, PG_DSN, assert_parity, sqlite_rows


def _huey(case):
    return Huey(name="app", storage_class=open_storage, sqlite_path=case.sqlite,
                pg_dsn=PG_DSN, state_path=case.state, table_prefix=case.prefix)


def test_cutover_sequence_with_tasks_enqueued_and_executed_between_steps():
    case = Case("l19").empty_db()
    case.backfill()
    case.cutover("sqlite", "dual")
    huey = _huey(case)

    @huey.task()
    def mul(a, b):
        return a * b

    try:
        results = [mul(i, 10) for i in range(1, 6)]
        # execute two tasks while reading sqlite and dual-writing
        for _ in range(2):
            task = huey.dequeue()
            assert task is not None
            huey.execute(task)
        assert_parity(case.sqlite, case.prefix)

        case.cutover("postgres", "dual")
        # drain and execute the rest while reading postgres; all results/payloads
        # must still land in both databases with matching IDs
        for _ in range(3):
            task = huey.dequeue()
            assert task is not None
            huey.execute(task)
        assert huey.storage.queue_size() == 0
        assert len(sqlite_rows(case.sqlite, "kv")) >= 5
        assert_parity(case.sqlite, case.prefix)
        values = sorted(r.get(timeout=5) for r in results)
        assert values == [10, 20, 30, 40, 50]

        # rollback to sqlite remains fully readable
        case.cutover("sqlite", "sqlite")
        for r in results:
            assert r.get(timeout=5) in values
        assert sqlite_rows(case.sqlite, "task") == []
    finally:
        huey.storage.close()