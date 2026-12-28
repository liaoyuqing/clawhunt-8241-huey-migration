from conftest import Case, PG_DSN, assert_parity, now, pg_exec, pg_rows, pg_scalar, run_cli, sqlite_rows


def test_prepare_dual_live_writes_backfill_superset_and_tamper_mismatch():
    case = Case("live").copy_seed()
    proc = run_cli(["prepare", "--sqlite", case.sqlite, "--pg-dsn", PG_DSN,
                    "--table-prefix", case.prefix])
    assert proc.returncode == 0
    assert pg_scalar("select count(*) from %s_task" % case.prefix) == 0
    assert pg_scalar("select last_value from %s_task_id_seq" % case.prefix) == 480
    assert pg_scalar("select last_value from %s_schedule_id_seq" % case.prefix) == 120

    case.cutover("sqlite", "dual")
    storage = case.store(name="app")
    try:
        storage.enqueue(b"live-task-1", priority=100)
        storage.enqueue(b"live-task-2", priority=5)
        storage.add_to_schedule(b"live-sched-1", now())
        storage.add_to_schedule(b"live-sched-2", now())
        storage.put_data(b"live:kv:1", b"one")
        storage.put_data(b"live:kv:2", b"two")
        assert storage.incr(b"task-rate", 1) == 38
    finally:
        storage.close()
    # dual writes before backfill already landed live rows with ids after the seed
    assert [r["id"] for r in pg_rows(case.prefix, "task")] == [481, 482]
    assert [r["id"] for r in pg_rows(case.prefix, "schedule")] == [121, 122]
    assert pg_scalar("select value from %s_counter where queue='app' and key='task-rate'" % case.prefix) == 38

    case.backfill()  # copies the 480/120/200/4 historical rows while live rows already exist
    report = case.report_json()
    assert report["status"] == "ok"
    expected = {
        "task": (482, 482, 0, 480),
        "schedule": (122, 122, 0, 120),
        "kv": (202, 202, 0, 200),
        "counter": (4, 4, 0, 0),
    }
    for table, (src_n, tgt_n, extra_n, inserted_n) in expected.items():
        entry = report["tables"][table]
        assert entry["source_count"] == src_n, (table, entry)
        assert entry["target_count"] == tgt_n, (table, entry)
        assert entry["matched_source_count"] == src_n, (table, entry)
        assert entry["extra_target_count"] == extra_n, (table, entry)
        assert entry["inserted_this_run"] == inserted_n, (table, entry)
        assert entry["ok"] is True and entry["source_sha256"] == entry["target_sha256"], (table, entry)
    assert_parity(case.sqlite, case.prefix)

    case.backfill()
    again = case.report_json()
    assert again["status"] == "ok"
    for entry in again["tables"].values():
        assert entry["inserted_this_run"] == 0 and entry["ok"] is True

    # a target-only row (extra) is allowed: it is counted but not a mismatch
    pg_exec("insert into %s_kv (queue, key, value) values (%%s, %%s, %%s)" % case.prefix,
            ("app", "pg-only-extra", b"extra"))
    case.backfill()
    superset = case.report_json()
    assert superset["status"] == "ok"
    kv = superset["tables"]["kv"]
    assert (kv["source_count"], kv["target_count"], kv["matched_source_count"], kv["extra_target_count"]) == (202, 203, 202, 1)
    assert kv["ok"] is True and kv["source_sha256"] == kv["target_sha256"]
    assert superset["tables"]["task"]["extra_target_count"] == 0
    pg_exec("delete from %s_kv where queue = %%s and key = %%s" % case.prefix, ("app", "pg-only-extra"))

    # a target row with a source key but different content must make verification fail (exit 1)
    kv_row = sqlite_rows(case.sqlite, "kv")[0]
    original = bytes.fromhex(kv_row["value"])
    pg_exec("update %s_kv set value = %%s where queue = %%s and key = %%s" % case.prefix,
            (b"TAMPERED", kv_row["queue"], kv_row["key"]))
    proc = case.backfill(expect=1)
    assert proc.returncode == 1
    bad = case.report_json()
    assert bad["status"] == "mismatch"
    assert bad["tables"]["kv"]["ok"] is False
    assert bad["tables"]["kv"]["matched_source_count"] == 201
    for table in ("task", "schedule", "counter"):
        assert bad["tables"][table]["ok"] is True, table
    pg_exec("update %s_kv set value = %%s where queue = %%s and key = %%s" % case.prefix,
            (original, kv_row["queue"], kv_row["key"]))
    case.backfill()
    fixed = case.report_json()
    assert fixed["status"] == "ok" and fixed["tables"]["kv"]["ok"] is True
    assert_parity(case.sqlite, case.prefix)