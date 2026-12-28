import sqlalchemy as sa

from conftest import engine, pg_rows, pg_scalar, sqlite_rows


def test_postgres_types_and_row_level_fidelity():
    with engine().connect() as conn:
        rows = conn.execute(
            sa.text(
                "SELECT column_name, data_type FROM information_schema.columns WHERE table_name='invoices'"
            )
        ).all()
    types = {r[0]: r[1] for r in rows}
    assert types["amount_cents"] == "bigint"
    assert types["issued_at"] == "timestamp with time zone"
    assert types["due_date"] == "date"
    assert types["period_start"] == "date"
    assert types["deleted_at"] == "timestamp with time zone"

    for table in ("members", "leases", "invoices", "audit_events", "outbox_events", "counters"):
        src, tgt = sqlite_rows(table), pg_rows(table)
        assert len(src) == len(tgt), table
        for idx in (0, len(src) // 2, len(src) - 1):
            assert src[idx] == tgt[idx], (table, idx)

    # the seed's half-cent leases keep their intentionally unusual rate
    special = [l for l in pg_rows("leases") if l["daily_rate_cents"] == 110 and l["unit_count"] == 1]
    assert special, "expected half-cent test leases in the seeded dataset"
    src_special = {l["id"] for l in sqlite_rows("leases") if l["daily_rate_cents"] == 110 and l["unit_count"] == 1}
    assert src_special == {l["id"] for l in special}
    assert pg_scalar("SELECT count(*) FROM leases WHERE daily_rate_cents = 110 AND unit_count = 1") == len(special)