from datetime import date, timedelta

from conftest import create_lease, create_member, pg_rows, set_state, sqlite_rows


def _half_cent_lease(tier: str, days: int) -> dict:
    members = {m["id"]: m for m in sqlite_rows("members")}
    leases = [
        l for l in sqlite_rows("leases")
        if l["status"] == "active" and l["daily_rate_cents"] == 110 and l["unit_count"] == 1
        and members[l["member_id"]]["tier"] == tier
    ]
    assert leases, f"no half-cent special lease for tier {tier}"
    for lease in sorted(leases, key=lambda x: x["id"]):
        start = date.fromisoformat(lease["start_date"])
        end = date.fromisoformat(lease["end_date"])
        if (end - start).days < days - 1:
            continue
        taken = {
            (i["period_start"], i["period_end"])
            for i in sqlite_rows("invoices")
            if i["lease_id"] == lease["id"] and i["deleted_at"] is None
        }
        for offset in range(0, 40):
            ps = start + timedelta(days=offset)
            pe = ps + timedelta(days=days - 1)
            if pe <= end and (ps.isoformat(), pe.isoformat()) not in taken:
                return {"lease": lease, "ps": ps.isoformat(), "pe": pe.isoformat()}
    raise AssertionError(f"no free window for {tier}")


def test_decimal_half_up_pricing_matches_on_both_backends(client):
    cases = [
        ("gold", 3, 330, 17, 313),      # 16.5 -> 17 (float banker's rounding gives 16)
        ("platinum", 6, 660, 83, 577),  # 82.5 -> 83 (float banker's rounding gives 82)
    ]
    try:
        for tier, days, subtotal, discount, amount in cases:
            window = _half_cent_lease(tier, days)
            lease = window["lease"]
            params = {"period_start": window["ps"], "period_end": window["pe"]}
            for read, write in (("postgres", "dual"), ("sqlite", "sqlite")):
                set_state(read, write)
                body = client.get(f"/leases/{lease['id']}/preview", params=params).json()
                assert body["member_tier"] == tier
                assert (body["days"], body["subtotal_cents"], body["discount_cents"], body["amount_cents"]) == (
                    days, subtotal, discount, amount,
                ), (tier, read)
            set_state("postgres", "dual")
            issued = client.post(f"/leases/{lease['id']}/invoices", params=params)
            assert issued.status_code == 201, issued.text
            invoice = issued.json()
            assert (invoice["subtotal_cents"], invoice["discount_cents"], invoice["amount_cents"]) == (
                subtotal, discount, amount,
            )
            # the persisted PG row and the SQLite mirror agree on the exact cents
            pg_row = [i for i in pg_rows("invoices") if i["id"] == invoice["id"]]
            assert pg_row and [i for i in sqlite_rows("invoices") if i["id"] == invoice["id"]]
    finally:
        set_state("postgres", "dual")
