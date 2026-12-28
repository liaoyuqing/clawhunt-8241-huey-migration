from huey import Huey
from huey.migration import open_storage

from conftest import Case, PG_DSN, assert_parity


def _huey(case):
    return Huey(name="app", storage_class=open_storage, sqlite_path=case.sqlite,
                pg_dsn=PG_DSN, state_path=case.state, table_prefix=case.prefix)


def test_real_huey_tasks_and_results_roundtrip_in_both_dual_modes():
    case = Case("h18").empty_db()
    case.backfill()
    case.cutover("sqlite", "dual")
    huey = _huey(case)

    @huey.task()
    def add(a, b):
        return a + b

    try:
        result = add(20, 22)
        task = huey.dequeue()
        assert task is not None and huey.execute(task) == 42
        assert result.get(timeout=5) == 42
        assert_parity(case.sqlite, case.prefix)

        case.cutover("postgres", "dual")
        result2 = add(1, 2)
        task2 = huey.dequeue()
        assert task2 is not None and huey.execute(task2) == 3
        assert result2.get(timeout=5) == 3
        assert_parity(case.sqlite, case.prefix)
    finally:
        huey.storage.close()
