"""Generate the deterministic synthetic v1 SQLite dataset (seed 20261228).

Rows: 2500 members + 1500 leases + 1000 invoices = 5000 business rows,
plus 5000 audit events, 5000 outbox events and 5 counters (15005 rows total).
All names are synthetic word combinations; no real companies, people or data.
"""
from __future__ import annotations

import argparse
import json
import random
import sys
from datetime import date, timedelta
from pathlib import Path

from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from memberhub.pricing import TIER_RATES, amount_breakdown, inclusive_days, next_billing_date
from memberhub.service import _canon, invoice_payload, lease_payload, member_payload
from memberhub.v1_models import (
    AuditEvent,
    Counter,
    Invoice,
    Lease,
    Member,
    OutboxEvent,
    V1Base,
)

SEED = 20261228
N_MEMBERS = 2500
N_LEASES = 1500
N_INVOICES = 1000

ADJECTIVES = [
    "Amber", "Brisk", "Cedar", "Dusk", "Echo", "Fern", "Gale", "Hazel",
    "Indigo", "Juniper", "Kelp", "Larch", "Maple", "Nimbus", "Opal", "Pine",
    "Quartz", "Reed", "Sage", "Tundra", "Umber", "Vale", "Willow", "Zephyr",
]
NOUNS = [
    "Atelier", "Bakery", "Carpentry", "Depot", "Exchange", "Foundry", "Gallery",
    "Hideaway", "Institute", "Joinery", "Kiln", "Lodge", "Market", "Nursery",
    "Orchard", "Pottery", "Quarry", "Roastery", "Studio", "Tavern",
    "Upholstery", "Vineyard", "Workshop", "Yard",
]


def rand_date(rng: random.Random, start: date, end: date) -> date:
    span = (end - start).days
    return start + timedelta(days=rng.randint(0, span))


def ts(d: date, rng: random.Random) -> str:
    return f"{d.isoformat()}T{rng.randint(0, 23):02d}:{rng.randint(0, 59):02d}:{rng.randint(0, 59):02d}Z"


def generate(out_path: Path) -> dict:
    rng = random.Random(SEED)
    if out_path.exists():
        out_path.unlink()
    engine = create_engine("sqlite:///" + str(out_path).replace("\\", "/"))
    V1Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine)

    members: list[dict] = []
    for i in range(1, N_MEMBERS + 1):
        mid = f"M-{i:06d}"
        tier = rng.choices(["silver", "gold", "platinum"], weights=[62, 28, 10])[0]
        r = rng.random()
        deleted = False
        if r < 0.80:
            status = "active"
        elif r < 0.90:
            status = "suspended"
        elif r < 0.95:
            status = "closed"
        else:
            status = rng.choice(["suspended", "closed"])
            deleted = True
        created = rand_date(rng, date(2023, 1, 1), date(2025, 3, 1))
        updated = min(date(2025, 6, 30), created + timedelta(days=rng.randint(0, 90)))
        deleted_at = None
        if deleted:
            updated = min(date(2025, 6, 30), created + timedelta(days=rng.randint(1, 60)))
            deleted_at = ts(updated, rng)
        name = f"{ADJECTIVES[(i - 1) % len(ADJECTIVES)]} {NOUNS[(i * 7) % len(NOUNS)]} {i:04d}"
        members.append(
            {
                "id": mid,
                "name": name,
                "tier": tier,
                "status": status,
                "seat_limit": rng.randint(2, 40),
                "created_at": ts(created, rng),
                "updated_at": ts(updated, rng),
                "deleted_at": deleted_at,
            }
        )

    active_pool = [m for m in members if m["status"] == "active" and m["deleted_at"] is None]
    rng.shuffle(active_pool)
    pool_idx = 0
    used_active: set[str] = set()
    leases: list[dict] = []
    for i in range(1, N_LEASES + 1):
        lid = f"L-{i:06d}"
        r = rng.random()
        status = "active" if r < 0.55 else ("ended" if r < 0.90 else "cancelled")
        if status == "active":
            member = None
            while pool_idx < len(active_pool):
                cand = active_pool[pool_idx]
                pool_idx += 1
                if cand["id"] not in used_active:
                    member = cand
                    used_active.add(cand["id"])
                    break
            if member is None:
                status = "ended"
                member = members[rng.randrange(N_MEMBERS)]
            start = rand_date(rng, date(2024, 1, 1), date(2024, 2, 29))
            duration = rng.randint(640, 730)
        else:
            member = members[rng.randrange(N_MEMBERS)]
            start = rand_date(rng, date(2024, 1, 1), date(2025, 3, 1))
            duration = rng.randint(30, 420)
        end = start + timedelta(days=duration - 1)
        units = rng.randint(1, 8)
        rate = TIER_RATES[member["tier"]]
        special = None
        if status == "active":
            if member["tier"] == "gold" and i % 7 == 0:
                rate, units, special = 110, 1, "gold-half-cent"
            elif member["tier"] == "platinum" and i % 11 == 0:
                rate, units, special = 110, 1, "platinum-half-cent"
        created = ts(start, rng)
        lease = {
            "id": lid,
            "member_id": member["id"],
            "unit_count": units,
            "start_date": start.isoformat(),
            "end_date": end.isoformat(),
            "billing_day": rng.randint(1, 28),
            "daily_rate_cents": rate,
            "status": status,
            "created_at": created,
            "updated_at": created,
            "_special": special,
        }
        leases.append(lease)

    member_by_id = {m["id"]: m for m in members}
    invoiceable = [l for l in leases if l["status"] in ("active", "ended")]
    invoices: list[dict] = []
    seen_period: set[tuple[str, str, str]] = set()
    i = 0
    while i < N_INVOICES:
        lease = invoiceable[rng.randrange(len(invoiceable))]
        start_d = date.fromisoformat(lease["start_date"])
        end_d = date.fromisoformat(lease["end_date"])
        offset = rng.randint(0, (end_d - start_d).days)
        ps = start_d + timedelta(days=offset)
        max_days = (end_d - ps).days + 1
        days = rng.randint(1, min(30, max_days))
        pe = ps + timedelta(days=days - 1)
        key = (lease["id"], ps.isoformat(), pe.isoformat())
        if key in seen_period:
            continue
        seen_period.add(key)
        i += 1
        member = member_by_id[lease["member_id"]]
        breakdown = amount_breakdown(
            lease["daily_rate_cents"], lease["unit_count"], inclusive_days(ps, pe), member["tier"]
        )
        r = rng.random()
        status = "paid" if r < 0.60 else ("void" if r < 0.65 else "open")
        issued_d = pe + timedelta(days=rng.randint(1, 20))
        issued_at = ts(issued_d, rng)
        due = next_billing_date(issued_d, lease["billing_day"]).isoformat()
        paid_at = None
        updated_at = issued_at
        if status == "paid":
            paid_d = issued_d + timedelta(days=rng.randint(1, 15))
            paid_at = ts(paid_d, rng)
            updated_at = paid_at
        invoice = {
            "id": f"I-{i:06d}",
            "invoice_no": f"INV-{i:06d}",
            "lease_id": lease["id"],
            "member_id": lease["member_id"],
            "period_start": ps.isoformat(),
            "period_end": pe.isoformat(),
            "days": breakdown["days"],
            "subtotal_cents": breakdown["subtotal_cents"],
            "discount_cents": breakdown["discount_cents"],
            "amount_cents": breakdown["amount_cents"],
            "status": status,
            "issued_at": issued_at,
            "due_date": due,
            "paid_at": paid_at,
            "created_at": issued_at,
            "updated_at": updated_at,
            "deleted_at": None,
        }
        invoices.append(invoice)

    audits: list[dict] = []
    outboxes: list[dict] = []
    aseq = 0
    oseq = 0
    for m in members:
        aseq += 1
        audits.append(
            {
                "id": f"A-{aseq:07d}",
                "entity_type": "member",
                "entity_id": m["id"],
                "action": "create",
                "actor": "seed",
                "payload": _canon(member_payload(m)),
                "created_at": m["created_at"],
            }
        )
        oseq += 1
        outboxes.append(
            {
                "id": f"O-{oseq:07d}",
                "dedupe_key": f"member:{m['id']}:created",
                "topic": "member.created",
                "aggregate_type": "member",
                "aggregate_id": m["id"],
                "payload": _canon({"member_id": m["id"], "tier": m["tier"]}),
                "created_at": m["created_at"],
                "published_at": None,
            }
        )
    for l in leases:
        aseq += 1
        audits.append(
            {
                "id": f"A-{aseq:07d}",
                "entity_type": "lease",
                "entity_id": l["id"],
                "action": "create",
                "actor": "seed",
                "payload": _canon(lease_payload(l)),
                "created_at": l["created_at"],
            }
        )
        oseq += 1
        outboxes.append(
            {
                "id": f"O-{oseq:07d}",
                "dedupe_key": f"lease:{l['id']}:created",
                "topic": "lease.created",
                "aggregate_type": "lease",
                "aggregate_id": l["id"],
                "payload": _canon({"lease_id": l["id"], "member_id": l["member_id"]}),
                "created_at": l["created_at"],
                "published_at": None,
            }
        )
    for inv in invoices:
        aseq += 1
        audits.append(
            {
                "id": f"A-{aseq:07d}",
                "entity_type": "invoice",
                "entity_id": inv["id"],
                "action": "issue",
                "actor": "seed",
                "payload": _canon(invoice_payload(inv)),
                "created_at": inv["created_at"],
            }
        )
        oseq += 1
        outboxes.append(
            {
                "id": f"O-{oseq:07d}",
                "dedupe_key": f"invoice:{inv['invoice_no']}:issued",
                "topic": "invoice.issued",
                "aggregate_type": "invoice",
                "aggregate_id": inv["id"],
                "payload": _canon(
                    {
                        "invoice_id": inv["id"],
                        "invoice_no": inv["invoice_no"],
                        "lease_id": inv["lease_id"],
                        "amount_cents": inv["amount_cents"],
                    }
                ),
                "created_at": inv["created_at"],
                "published_at": None,
            }
        )

    counters = {
        "member": N_MEMBERS,
        "lease": N_LEASES,
        "invoice": N_INVOICES,
        "audit": aseq,
        "outbox": oseq,
    }

    with Session() as s:
        for m in members:
            s.add(Member(**m))
        for l in leases:
            row = {k: v for k, v in l.items() if not k.startswith("_")}
            s.add(Lease(**row))
        for inv in invoices:
            s.add(Invoice(**inv))
        for a in audits:
            s.add(AuditEvent(**a))
        for o in outboxes:
            s.add(OutboxEvent(**o))
        for name, value in counters.items():
            s.add(Counter(name=name, value=value))
        s.commit()
    engine.dispose()
    specials = [l["id"] for l in leases if l.get("_special")]
    return {
        "seed": SEED,
        "out": str(out_path),
        "members": len(members),
        "leases": len(leases),
        "invoices": len(invoices),
        "audit_events": len(audits),
        "outbox_events": len(outboxes),
        "counters": counters,
        "special_leases": specials[:12],
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", default=str(Path(__file__).resolve().parent.parent / "data" / "memberhub.db"))
    args = parser.parse_args()
    summary = generate(Path(args.out))
    print(json.dumps(summary, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
