from conftest import Case, pg_scalar, sqlite_rows


def test_open_storage_defaults_to_sqlite_without_touching_postgres():
    case = Case("d").copy_seed()
    storage = case.store(name="app")
    try:
        rows = [r for r in sqlite_rows(case.sqlite, "task") if r["queue"] == "app"]
        rows.sort(key=lambda r: (-r["priority"], r["id"]))
        expected = bytes.fromhex(rows[0]["data"])
        assert storage.queue_size() == 420
        assert storage.dequeue() == expected
        assert storage.queue_size() == 419
        assert pg_scalar("select to_regclass(%s)", (case.prefix + "_task",)) is None
    finally:
        storage.close()
