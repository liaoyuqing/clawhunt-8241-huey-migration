from concurrent.futures import ThreadPoolExecutor

from conftest import (
    NOW, api, create_lease, create_member, issue, pg_scalar, set_state, sqlite_scalar,
)


def test_full_cutover_reads_and_writes_postgres_only_with_pg_concurrency(client):
    set_state("postgres", "postgres")
    member = create_member(client, "Cutover Probe", tier="silver")
    lease = create_lease(client, member["id"], "2026-07-01", "2026-07-31", 10, 2)
    invoice = issue(client, lease["id"], "2026-07-01", "2026-07-15")

    # silver rate 110 cents x 2 units x 15 inclusive days, no discount
    assert invoice["status"] == "open" and invoice["amount_cents"] == 3300
    assert pg_scalar("SELECT count(*) FROM members WHERE id = :id", {"id": member["id"]}) == 1
    assert sqlite_scalar("SELECT count(*) FROM members WHERE id = ?", (member["id"],)) == 0
    assert client.get(f"/members/{member['id']}").status_code == 200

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
    assert all(body["status"] == "paid" and body["paid_at"] == NOW for _, body in results)
    assert pg_scalar(
        "SELECT count(*) FROM audit_events WHERE entity_id = :id AND action = 'pay'", {"id": invoice["id"]}
    ) == 1
    assert pg_scalar(
        "SELECT count(*) FROM outbox_events WHERE dedupe_key = :k",
        {"k": f"invoice:{invoice['invoice_no']}:paid"},
    ) == 1
    assert pg_scalar("SELECT value FROM counters WHERE name = 'audit'") == before["audit"] + 1
    assert pg_scalar("SELECT value FROM counters WHERE name = 'outbox'") == before["outbox"] + 1

    member2 = create_member(client, "PG Issue Probe", tier="gold")
    lease2 = create_lease(client, member2["id"], "2026-08-01", "2026-08-20", 12, 3)
    params = {"period_start": "2026-08-01", "period_end": "2026-08-10"}

    def do_issue(_):
        with api() as c:
            r = c.post(f"/leases/{lease2['id']}/invoices", params=params)
            return r.status_code, r.json()

    with ThreadPoolExecutor(max_workers=4) as pool:
        issued = list(pool.map(do_issue, range(4)))
    codes = sorted(code for code, _ in issued)
    assert codes == [200, 200, 200, 201], issued
    ids = {body["id"] for _, body in issued}
    assert len(ids) == 1
    invoice2_id = ids.pop()
    assert pg_scalar(
        "SELECT count(*) FROM invoices WHERE lease_id = :l AND period_start = DATE '2026-08-01' AND deleted_at IS NULL",
        {"l": lease2["id"]},
    ) == 1
    assert pg_scalar(
        "SELECT count(*) FROM audit_events WHERE entity_id = :id AND action = 'issue'", {"id": invoice2_id}
    ) == 1
    assert pg_scalar(
        "SELECT count(*) FROM outbox_events WHERE aggregate_id = :id AND topic = 'invoice.issued'", {"id": invoice2_id}
    ) == 1

    # sqlite is frozen after the full cutover: none of these four rows reached it
    assert sqlite_scalar("SELECT count(*) FROM members WHERE id = ?", (member2["id"],)) == 0
    assert sqlite_scalar("SELECT count(*) FROM leases WHERE id = ?", (lease2["id"],)) == 0
    assert sqlite_scalar("SELECT count(*) FROM invoices WHERE id = ?", (invoice2_id,)) == 0
    assert sqlite_scalar("SELECT count(*) FROM audit_events WHERE entity_id = ?", (invoice2_id,)) == 0