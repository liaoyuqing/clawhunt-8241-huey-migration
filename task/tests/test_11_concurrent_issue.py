from concurrent.futures import ThreadPoolExecutor

from conftest import api, create_lease, create_member, pg_rows, pg_scalar, sqlite_rows


def test_concurrent_invoice_issue_is_idempotent_in_dual_mode(client):
    member = create_member(client, "Issue Probe", tier="silver")
    lease = create_lease(client, member["id"], "2026-06-01", "2026-06-30", 10, 1)
    params = {"period_start": "2026-06-01", "period_end": "2026-06-15"}

    def do_issue(_):
        with api() as c:
            r = c.post(f"/leases/{lease['id']}/invoices", params=params)
            return r.status_code, r.json()

    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(do_issue, range(4)))

    codes = sorted(code for code, _ in results)
    assert codes == [200, 200, 200, 201], results
    ids = {body["id"] for _, body in results}
    assert len(ids) == 1, ids
    invoice_id = ids.pop()
    assert pg_scalar(
        "SELECT count(*) FROM invoices WHERE lease_id = :l AND period_start = DATE '2026-06-01' AND deleted_at IS NULL",
        {"l": lease["id"]},
    ) == 1
    assert pg_scalar(
        "SELECT count(*) FROM audit_events WHERE entity_id = :id AND action = 'issue'", {"id": invoice_id}
    ) == 1
    assert pg_scalar(
        "SELECT count(*) FROM outbox_events WHERE aggregate_id = :id AND topic = 'invoice.issued'", {"id": invoice_id}
    ) == 1
    for table in ("invoices", "audit_events", "outbox_events", "counters"):
        assert pg_rows(table) == sqlite_rows(table), table
