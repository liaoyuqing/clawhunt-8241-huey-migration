from conftest import pg_rows, sqlite_rows


def test_audit_outbox_and_counters_are_identical_after_dual_writes():
    for table in ("members", "leases", "invoices", "audit_events", "outbox_events", "counters"):
        sqlite_copy, pg_copy = sqlite_rows(table), pg_rows(table)
        assert sqlite_copy == pg_copy, f"{table} diverged between SQLite and PostgreSQL"
        if table == "audit_events":
            assert any(a["actor"] == "api" for a in pg_copy)
        if table == "outbox_events":
            assert any(o["topic"] == "invoice.paid" for o in pg_copy)
