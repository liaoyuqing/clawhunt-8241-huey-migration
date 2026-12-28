from conftest import (
    create_lease, create_member, pg_rows, pg_scalar, set_state, sqlite_rows, state_on_disk,
)


def test_dual_write_modes_keep_sqlite_and_postgres_identical(client):
    try:
        set_state("sqlite", "sqlite")
        assert state_on_disk() == {"read_backend": "sqlite", "write_backend": "sqlite"}
        # no writes happen in sqlite-only mode after the backfill snapshot
        seed = client.get("/members/M-000001")
        assert seed.status_code == 200 and seed.json()["id"] == "M-000001"

        set_state("sqlite", "dual")
        a = create_member(client, "Dual Probe Alpha")
        assert a["id"] == "M-002501"
        assert client.get(f"/members/{a['id']}").json() == a
        assert pg_scalar("SELECT count(*) FROM members WHERE id = :id", {"id": a["id"]}) == 1
        lease = create_lease(client, a["id"], "2026-02-01", "2026-02-10", 5, 1)
        assert lease["id"] == "L-001501" and lease["daily_rate_cents"] == 110
        assert pg_rows("members") == sqlite_rows("members")
        assert pg_rows("leases") == sqlite_rows("leases")
        assert pg_rows("audit_events") == sqlite_rows("audit_events")
        assert pg_rows("outbox_events") == sqlite_rows("outbox_events")
        assert pg_rows("counters") == sqlite_rows("counters")

        set_state("postgres", "dual")
        b = create_member(client, "Dual Probe Beta", tier="gold")
        assert b["id"] == "M-002502"
        assert client.get(f"/members/{b['id']}").json()["tier"] == "gold"
        patched = client.patch(f"/members/{a['id']}", json={"seat_limit": 9})
        assert patched.status_code == 200 and patched.json()["seat_limit"] == 9

        # every table, including counters, is identical after mixed dual-write phases
        for table in ("members", "leases", "invoices", "audit_events", "outbox_events", "counters"):
            assert pg_rows(table) == sqlite_rows(table), table
        assert state_on_disk() == {"read_backend": "postgres", "write_backend": "dual"}
    finally:
        set_state("postgres", "dual")
