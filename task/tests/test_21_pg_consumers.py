import threading

from huey import Huey
from huey.migration import open_storage

from conftest import Case, PG_DSN, pg_rows


def test_postgres_only_parallel_task_execution_is_exactly_once():
    case = Case("c21").empty_db()
    case.backfill()
    case.cutover("postgres", "postgres")
    huey = Huey(name="app", storage_class=open_storage, sqlite_path=case.sqlite,
                pg_dsn=PG_DSN, state_path=case.state, table_prefix=case.prefix,
                blocking=False)
    seen = {}
    lock = threading.Lock()

    @huey.task()
    def work(value):
        with lock:
            seen[value] = seen.get(value, 0) + 1
        return value * 2

    try:
        total = 240
        results = [work(i) for i in range(total)]
        collected = []
        collect_lock = threading.Lock()

        def drain():
            worker = Huey(name="app", storage_class=open_storage, sqlite_path=case.sqlite,
                          pg_dsn=PG_DSN, state_path=case.state, table_prefix=case.prefix,
                          blocking=False)
            worker._registry = huey._registry
            local = []
            try:
                while True:
                    task = worker.dequeue()
                    if task is None:
                        break
                    worker.execute(task)
                    local.append(task.id)
            finally:
                worker.storage.close()
                with collect_lock:
                    collected.extend(local)

        threads = [threading.Thread(target=drain) for _ in range(6)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(60)
        assert all(not t.is_alive() for t in threads)
        assert len(seen) == total and all(v == 1 for v in seen.values()), "task executed more than once"
        assert len(collected) == total == len(set(collected))
        assert len(pg_rows(case.prefix, "kv")) == total
        assert [r.get(timeout=5) for r in results] == [i * 2 for i in range(total)]
    finally:
        huey.storage.close()