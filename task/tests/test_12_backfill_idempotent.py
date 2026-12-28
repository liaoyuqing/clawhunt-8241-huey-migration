from conftest import Case, SEED_COUNTS, pg_scalar


def test_backfill_rerun_is_a_noop_with_identical_report():
    case = Case("bi").copy_seed()
    case.backfill()
    first = case.report_json()
    counts_first = {t: pg_scalar("select count(*) from %s_%s" % (case.prefix, t)) for t in SEED_COUNTS}

    case.backfill()
    second = case.report_json()
    assert second["status"] == "ok"
    for table, count in SEED_COUNTS.items():
        entry = second["tables"][table]
        assert entry["target_count"] == count
        assert entry["inserted_this_run"] == 0, (table, entry)
        assert entry["source_sha256"] == first["tables"][table]["source_sha256"]
        assert entry["target_sha256"] == first["tables"][table]["target_sha256"]
    counts_second = {t: pg_scalar("select count(*) from %s_%s" % (case.prefix, t)) for t in SEED_COUNTS}
    assert counts_second == counts_first