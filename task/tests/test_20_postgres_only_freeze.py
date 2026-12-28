from huey import Huey
from huey.migration import open_storage

from conftest import Case, PG_DSN, digest, pg_rows, sqlite_rows


def test_full_cutover_freezes_sqlite_and_serves_everything_from_postgres():
    case = Case("f20").empty_db()
    case.backfill()
    case.cutover("sqlite", "dual")
    case.cutover("postgres", "dual")
    case.cutover("postgres", "postgres")
    huey = Huey(name="app", storage_class=open_storage, sqlite_path=case.sqlite,
                pg_dsn=PG_DSN, state_path=case.state, table_prefix=case.prefix)

    @huey.task()
    def ident(value):
        return value

    try:
        before = {t: digest(sqlite_rows(case.sqlite, t)) for t in ("task", "schedule", "kv", "counter")}
        results = [ident(i) for i in range(8)]
        observer = case.store(name="app")
        try:
            assert observer.queue_size() == 8, "queue_size must read the postgres backend"
            queued = observer.enqueued_items()
            assert len(queued) == 8 and all(isinstance(x, bytes) and x for x in queued)
        finally:
            observer.close()
        for _ in range(8):
            task = huey.dequeue()
            assert task is not None
            huey.execute(task)
        assert len(pg_rows(case.prefix, "kv")) >= 8
        reader = case.store(name="app")
        try:
            assert len(reader.result_items()) == 8, "result_items must read the postgres backend"
            assert reader.result_store_size() == 8
        finally:
            reader.close()
        after = {t: digest(sqlite_rows(case.sqlite, t)) for t in ("task", "schedule", "kv", "counter")}
        assert before == after, "sqlite must be frozen after postgres/postgres cutover"
        assert [r.get(timeout=5) for r in results] == list(range(8))
    finally:
        huey.storage.close()