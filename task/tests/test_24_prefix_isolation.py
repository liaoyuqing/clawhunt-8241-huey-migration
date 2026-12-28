from huey.storage import PostgresStorage

from conftest import Case, PG_DSN, pg_scalar


def test_table_prefix_sanitizing_and_queue_isolation():
    raw_prefix = "zz-!dirty.prefix_1"
    clean = "zzdirtyprefix_1"
    storage = PostgresStorage(name="alpha", dsn=PG_DSN, blocking=False, table_prefix=raw_prefix)
    beta = PostgresStorage(name="beta", dsn=PG_DSN, blocking=False, table_prefix=raw_prefix)
    try:
        storage.enqueue(b"for-alpha", priority=1)
        storage.add_to_schedule(b"sched-alpha", __import__("datetime").datetime.now(__import__("datetime").timezone.utc))
        storage.put_data(b"k", b"alpha", is_result=True)
        assert storage.incr(b"counter", 5) == 5
        assert storage.queue_size() == 1 and beta.queue_size() == 0
        assert beta.enqueued_items() == [] and beta.scheduled_items() == []
        beta.put_data(b"k", b"beta", is_result=True)
        assert storage.peek_data(b"k") == b"alpha"
        assert beta.peek_data(b"k") == b"beta"
        assert beta.incr(b"counter", 1) == 1
        assert storage.dequeue() == b"for-alpha" and beta.dequeue() is None
        assert pg_scalar("select to_regclass(%s)", (clean + "_task",)) is not None
        assert pg_scalar("select to_regclass(%s)", (clean + "_kv",)) is not None
    finally:
        storage.close()
        beta.close()

    case = Case("pf").copy_seed()
    proc = case.backfill()
    report = case.report_json()
    assert report["table_prefix"] == case.prefix

    raw = "backfill-!prefix.9"
    clean2 = "backfillprefix9"
    import subprocess, sys
    from conftest import cli_env
    proc = subprocess.run([sys.executable, "-m", "huey.migration", "backfill", "--sqlite", case.sqlite,
                           "--pg-dsn", PG_DSN, "--table-prefix", raw, "--report", case.report],
                          cwd="/app", env=cli_env(), capture_output=True, text=True, timeout=120)
    assert proc.returncode == 0, proc.stderr[-800:]
    assert pg_scalar("select to_regclass(%s)", (clean2 + "_task",)) is not None