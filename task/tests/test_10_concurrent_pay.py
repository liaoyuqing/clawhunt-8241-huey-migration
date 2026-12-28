from concurrent.futures import ThreadPoolExecutor

from conftest import (
    APP_URL, NOW, api, create_lease, create_member, issue, pg_rows, pg_scalar, sqlite_rows,
)


def test_concurrent_pay_is_idempotent_in_dual_mode(client):
    member = create_member(client, "Pay Probe", tier="silver")
    lease = create_lease(client, member["id"], "2026-05-01", "2026-05-31", 5, 1)
    invoice = issue(client, lease["id"], "2026-05-01", "2026-05-10")
    assert invoice["status"] == "open"
    before = {
        name: pg_scalar("SELECT value FROM counters WHERE name = :name", {"name": name})
        for name in ("audit", "outbox")
    }

    def do_pay(_):
        with api() as c:
            r = c.post(f"/invoices/{invoice['id']}/pay")
            return r.status_code, r.json()

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(do_pay, range(8)))

    assert all(code == 200 for code, _ in results), results
    bodies = [body for _, body in results]
    assert all(b["status"] == "paid" and b["paid_at"] == NOW for b in bodies)
    assert len({b["paid_at"] for b in bodies}) == 1
    assert pg_scalar(
        "SELECT count(*) FROM audit_events WHERE entity_id = :id AND action = 'pay'", {"id": invoice["id"]}
    ) == 1
    assert pg_scalar(
        "SELECT count(*) FROM outbox_events WHERE dedupe_key = :k",
        {"k": f"invoice:{invoice['invoice_no']}:paid"},
    ) == 1
    assert pg_scalar("SELECT value FROM counters WHERE name = 'audit'") == before["audit"] + 1
    assert pg_scalar("SELECT value FROM counters WHERE name = 'outbox'") == before["outbox"] + 1
    for table in ("members", "leases", "invoices", "audit_events", "outbox_events", "counters"):
        assert pg_rows(table) == sqlite_rows(table), table
