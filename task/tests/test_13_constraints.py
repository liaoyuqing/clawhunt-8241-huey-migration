import sqlalchemy as sa

from conftest import DATE_COLS, PG_URL, TABLE_COLUMNS, TS_COLS, engine, pg_rows, pg_scalar, set_state

DSN = PG_URL.replace("postgresql+psycopg://", "postgresql://")


def _connect():
    import psycopg
    return psycopg.connect(DSN, autocommit=True)


def _typed(table: str, row: dict) -> dict:
    from datetime import date, datetime
    out = {}
    for col in TABLE_COLUMNS[table]:
        value = row.get(col)
        if value is not None and col in TS_COLS:
            value = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        elif value is not None and col in DATE_COLS:
            value = date.fromisoformat(str(value))
        out[col] = value
    return out


def _insert_sql(table: str, cols: list[str]) -> str:
    placeholders = ", ".join(f"%({c})s" for c in cols)
    return f"INSERT INTO {table} ({', '.join(cols)}) VALUES ({placeholders})"


def _expect_violation(table: str, row: dict, sqlstate: str, cols: list[str] | None = None):
    import psycopg
    cols = cols or TABLE_COLUMNS[table]
    sql = _insert_sql(table, cols)
    params = _typed(table, row)
    with _connect() as conn:
        try:
            conn.execute(sql, {c: params[c] for c in cols})
        except psycopg.Error as exc:
            assert exc.sqlstate == sqlstate, (table, row, exc.sqlstate, str(exc))
            return
    raise AssertionError(f"expected sqlstate {sqlstate} for {table} insert, but it succeeded")


def test_postgres_partial_unique_indexes_and_check_constraints():
    try:
        set_state("postgres", "postgres")
        indexdef = pg_scalar(
            "SELECT indexdef FROM pg_indexes WHERE schemaname='public' AND indexname='uq_invoices_live_period'"
        )
        assert "UNIQUE" in indexdef and "deleted_at IS NULL" in indexdef, indexdef

        live = next(i for i in pg_rows("invoices") if i["deleted_at"] is None)
        duplicate = dict(live, id="I-900001", invoice_no="INV-900001")
        _expect_violation("invoices", duplicate, "23505")

        soft_deleted = dict(live, id="I-900002", invoice_no="INV-900002", deleted_at="2026-01-01T00:00:00Z")
        with _connect() as conn:
            conn.execute(_insert_sql("invoices", TABLE_COLUMNS["invoices"]), _typed("invoices", soft_deleted))
            conn.execute("DELETE FROM invoices WHERE id = 'I-900002'")

        outbox = pg_rows("outbox_events")[0]
        _expect_violation("outbox_events", dict(outbox, id="O-900001"), "23505")

        member = pg_rows("members")[0]
        _expect_violation("members", dict(member, id="M-900001", tier="diamond"), "23514")
        _expect_violation("members", dict(member, id="M-900002", status="paused"), "23514")
        _expect_violation("members", dict(member, id="M-900003", seat_limit=0), "23514")

        lease = pg_rows("leases")[0]
        _expect_violation("leases", dict(lease, id="L-900001", unit_count=0), "23514")
        _expect_violation("leases", dict(lease, id="L-900002", billing_day=29), "23514")
        _expect_violation("leases", dict(lease, id="L-900003", end_date="2000-01-01"), "23514")

        _expect_violation(
            "invoices", dict(live, id="I-900003", invoice_no="INV-900003", deleted_at="2026-01-01T00:00:00Z", amount_cents=-1), "23514"
        )
        _expect_violation(
            "invoices", dict(live, id="I-900004", invoice_no="INV-900004", deleted_at="2026-01-01T00:00:00Z", status="cancelled"), "23514"
        )

        # failed inserts left no rows behind
        assert pg_scalar("SELECT count(*) FROM members WHERE id LIKE 'M-9000%'") == 0
        assert pg_scalar("SELECT count(*) FROM invoices WHERE id LIKE 'I-9000%'") == 0
        assert pg_scalar("SELECT count(*) FROM outbox_events WHERE id LIKE 'O-9000%'") == 0
    finally:
        pass  # the suite stays in postgres/postgres for the final cutover test
