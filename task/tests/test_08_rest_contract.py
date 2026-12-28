from conftest import NOW, create_lease, create_member, set_state


def test_rest_contract_end_to_end_and_validation_parity(client):
    member = create_member(client, "Flow Probe", tier="gold", seat_limit=9)
    assert member["id"] == "M-002504"
    lease = create_lease(client, member["id"], "2026-03-01", "2026-03-10", 15, 2)
    assert lease["id"] == "L-001502" and lease["daily_rate_cents"] == 95

    params = {"period_start": "2026-03-01", "period_end": "2026-03-10"}
    preview = client.get(f"/leases/{lease['id']}/preview", params=params)
    assert preview.status_code == 200
    expected_preview = {
        "lease_id": lease["id"], "member_tier": "gold",
        "period_start": "2026-03-01", "period_end": "2026-03-10",
        "days": 10, "subtotal_cents": 1900, "discount_cents": 95, "amount_cents": 1805,
    }
    assert preview.json() == expected_preview

    issued = client.post(f"/leases/{lease['id']}/invoices", params=params)
    assert issued.status_code == 201, issued.text
    invoice = issued.json()
    assert invoice["id"] == "I-001001" and invoice["invoice_no"] == "INV-001001"
    assert invoice["status"] == "open" and invoice["amount_cents"] == 1805
    assert invoice["due_date"] == "2027-01-15" and invoice["paid_at"] is None
    again = client.post(f"/leases/{lease['id']}/invoices", params=params)
    assert again.status_code == 200 and again.json() == invoice
    assert client.get(f"/invoices/{invoice['id']}").json() == invoice

    paid = client.post(f"/invoices/{invoice['id']}/pay")
    assert paid.status_code == 200
    paid_invoice = paid.json()
    assert paid_invoice["status"] == "paid" and paid_invoice["paid_at"] == NOW
    paid_again = client.post(f"/invoices/{invoice['id']}/pay")
    assert paid_again.status_code == 200 and paid_again.json() == paid_invoice

    # the same reads must come back from the legacy SQLite backend during rollback
    try:
        set_state("sqlite", "sqlite")
        assert client.get(f"/invoices/{invoice['id']}").json() == paid_invoice
        assert client.get(f"/leases/{lease['id']}/preview", params=params).json() == expected_preview
        assert client.get(f"/members/{member['id']}").json() == member
    finally:
        set_state("postgres", "dual")

    assert client.get("/members/M-999999").status_code == 404
    bad_name = client.post("/members", json={"name": "", "tier": "silver"})
    assert bad_name.status_code == 422 and bad_name.json()["detail"] == "invalid_name"
    bad_tier = client.post("/members", json={"name": "Bad Tier", "tier": "diamond"})
    assert bad_tier.status_code == 422 and bad_tier.json()["detail"] == "invalid_tier"

    closed = client.patch(f"/members/{member['id']}", json={"status": "closed"})
    assert closed.status_code == 200 and closed.json()["status"] == "closed"
    locked = client.patch(f"/members/{member['id']}", json={"seat_limit": 7})
    assert locked.status_code == 409 and locked.json()["detail"] == "member_closed"

    other = create_member(client, "Overlap Probe")
    first_lease = create_lease(client, other["id"], "2026-04-01", "2026-04-10", 5, 1)
    overlap = client.post(
        "/leases",
        json={"member_id": other["id"], "unit_count": 1, "start_date": "2026-04-05", "end_date": "2026-04-15", "billing_day": 5},
    )
    assert overlap.status_code == 409 and overlap.json()["detail"] == "lease_overlap"
    cancel = client.post(f"/leases/{lease['id']}/cancel")
    assert cancel.status_code == 409 and cancel.json()["detail"] == "lease_has_invoices"
    outside = client.post(
        f"/leases/{first_lease['id']}/invoices",
        params={"period_start": "2026-03-01", "period_end": "2026-03-02"},
    )
    assert outside.status_code == 422 and outside.json()["detail"] == "period_out_of_lease"
    blocked_delete = client.delete(f"/members/{other['id']}")
    assert blocked_delete.status_code == 409
    assert blocked_delete.json()["detail"] == "member_has_active_leases"
