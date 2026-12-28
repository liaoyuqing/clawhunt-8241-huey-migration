from huey.storage import PostgresStorage

from conftest import Case, SEED_COUNTS, assert_parity, now, pg_scalar, sqlite_rows


def test_backfill_report_rows_and_sequences():
    case = Case("bf").copy_seed()
    case.backfill()
    report = case.report_json()
    assert report["status"] == "ok"
    assert report["table_prefix"] == case.prefix
    assert set(report["tables"]) == set(SEED_COUNTS)
    for table, count in SEED_COUNTS.items():
        entry = report["tables"][table]
        assert entry["source_count"] == count == entry["target_count"], table
        assert entry["source_sha256"] == entry["target_sha256"]
        assert len(entry["source_sha256"]) == 64 and entry["ok"] is True
        assert entry["matched_source_count"] == count and entry["extra_target_count"] == 0
    assert_parity(case.sqlite, case.prefix)
    assert max(r["id"] for r in sqlite_rows(case.sqlite, "task")) == 480
    assert pg_scalar("select max(id) from %s_task" % case.prefix) == 480

    storage = PostgresStorage(name="app", dsn=__import__("conftest").PG_DSN, blocking=False,
                             table_prefix=case.prefix)
    try:
        storage.enqueue(b"new-task", priority=9)
        storage.add_to_schedule(b"new-sched", now())
    finally:
        storage.close()
    assert pg_scalar("select max(id) from %s_task" % case.prefix) == 481
    assert pg_scalar("select max(id) from %s_schedule" % case.prefix) == 121

    from conftest import pg_rows
    newest = [r for r in pg_rows(case.prefix, "task") if r["id"] == 481][0]
    assert newest["queue"] == "app" and bytes.fromhex(newest["data"]) == b"new-task"