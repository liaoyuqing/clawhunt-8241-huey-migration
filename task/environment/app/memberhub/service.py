"""Business operations shared by all persistence backends.

A Store provides:
- write(fn): run fn(tx) inside one transaction; tx exposes next_seq/get_*/insert_*/update_*.
- get_member/get_lease/get_invoice/get_invoice_by_period: read-only lookups.
The same command functions therefore run unchanged on SQLite, PostgreSQL or a
dual-write store, which is what keeps REST contracts and audit rows identical.
"""
from __future__ import annotations

import json
from datetime import date
from typing import Any

from sqlalchemy.exc import IntegrityError

from . import clock
from .pricing import (
    MAX_LEASE_DAYS,
    MAX_SEAT_LIMIT,
    MAX_UNITS,
    MEMBER_STATUSES,
    MEMBER_STATUS_TRANSITIONS,
    TIER_RATES,
    VALID_TIERS,
    amount_breakdown,
    inclusive_days,
    next_billing_date,
    status_transition_allowed,
    tier_transition_allowed,
)


class ApiError(Exception):
    def __init__(self, status: int, detail: str):
        super().__init__(detail)
        self.status = status
        self.detail = detail


def _canon(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def member_payload(row: dict) -> dict:
    keys = (
        "id",
        "name",
        "tier",
        "status",
        "seat_limit",
        "created_at",
        "updated_at",
        "deleted_at",
    )
    return {k: row[k] for k in keys}


def lease_payload(row: dict) -> dict:
    keys = (
        "id",
        "member_id",
        "unit_count",
        "start_date",
        "end_date",
        "billing_day",
        "daily_rate_cents",
        "status",
        "created_at",
        "updated_at",
    )
    return {k: row[k] for k in keys}


def invoice_payload(row: dict) -> dict:
    keys = (
        "id",
        "invoice_no",
        "lease_id",
        "member_id",
        "period_start",
        "period_end",
        "days",
        "subtotal_cents",
        "discount_cents",
        "amount_cents",
        "status",
        "issued_at",
        "due_date",
        "paid_at",
        "created_at",
        "updated_at",
    )
    return {k: row[k] for k in keys}


def _clean_actor(actor: str | None) -> str:
    value = (actor or "api").strip()
    return value[:64] if value else "api"


def _audit(
    tx,
    entity_type: str,
    entity_id: str,
    action: str,
    actor: str,
    payload_obj: Any,
    now_iso: str,
) -> str:
    seq = tx.next_seq("audit")
    aid = f"A-{seq:07d}"
    tx.insert_audit(
        {
            "id": aid,
            "entity_type": entity_type,
            "entity_id": entity_id,
            "action": action,
            "actor": actor,
            "payload": _canon(payload_obj),
            "created_at": now_iso,
        }
    )
    return aid


def _outbox(
    tx,
    dedupe_key: str,
    topic: str,
    aggregate_type: str,
    aggregate_id: str,
    payload_obj: Any,
    now_iso: str,
) -> str:
    seq = tx.next_seq("outbox")
    oid = f"O-{seq:07d}"
    tx.insert_outbox(
        {
            "id": oid,
            "dedupe_key": dedupe_key,
            "topic": topic,
            "aggregate_type": aggregate_type,
            "aggregate_id": aggregate_id,
            "payload": _canon(payload_obj),
            "created_at": now_iso,
            "published_at": None,
        }
    )
    return oid


def _parse_date(value: Any, detail: str = "invalid_date") -> date:
    if not isinstance(value, str):
        raise ApiError(422, detail)
    try:
        return date.fromisoformat(value)
    except ValueError:
        raise ApiError(422, detail)


def _a_str(value: Any, key: str, max_len: int = 120) -> str:
    if not isinstance(value, str) or not value.strip() or len(value.strip()) > max_len:
        raise ApiError(422, key)
    return value.strip()


def _a_int(value: Any, key: str, lo: int, hi: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not (lo <= value <= hi):
        raise ApiError(422, key)
    return value


def _member_fields(body: dict, partial: bool) -> dict:
    out: dict = {}
    if not partial or "name" in body:
        out["name"] = _a_str(body.get("name"), "invalid_name")
    if not partial or "tier" in body:
        tier = body.get("tier", "silver" if not partial else None)
        if tier not in VALID_TIERS:
            raise ApiError(422, "invalid_tier")
        out["tier"] = tier
    if not partial or "status" in body:
        status = body.get("status", "active" if not partial else None)
        if status not in MEMBER_STATUSES:
            raise ApiError(422, "invalid_status")
        out["status"] = status
    if not partial or "seat_limit" in body:
        seat = body.get("seat_limit", 5 if not partial else None)
        out["seat_limit"] = _a_int(seat, "invalid_seat_limit", 1, MAX_SEAT_LIMIT)
    return out


def create_member(store, actor: str | None, body: dict) -> tuple[int, dict]:
    if not isinstance(body, dict):
        raise ApiError(422, "invalid_body")
    fields = _member_fields(body, partial=False)
    actor = _clean_actor(actor)
    now_iso = clock.iso(clock.now())

    def fn(tx):
        seq = tx.next_seq("member")
        mid = f"M-{seq:06d}"
        row = {
            "id": mid,
            "name": fields["name"],
            "tier": fields["tier"],
            "status": fields["status"],
            "seat_limit": fields["seat_limit"],
            "created_at": now_iso,
            "updated_at": now_iso,
            "deleted_at": None,
        }
        tx.insert_member(row)
        _audit(tx, "member", mid, "create", actor, member_payload(row), now_iso)
        _outbox(
            tx,
            f"member:{mid}:created",
            "member.created",
            "member",
            mid,
            {"member_id": mid, "tier": fields["tier"]},
            now_iso,
        )
        return 201, member_payload(row)

    return store.write(fn)


def get_member(store, member_id: str) -> tuple[int, dict]:
    row = store.get_member(member_id)
    if row is None:
        raise ApiError(404, "member_not_found")
    return 200, member_payload(row)


def update_member(store, actor: str | None, member_id: str, body: dict) -> tuple[int, dict]:
    if not isinstance(body, dict):
        raise ApiError(422, "invalid_body")
    requested = _member_fields(body, partial=True)
    actor = _clean_actor(actor)
    now_iso = clock.iso(clock.now())

    def fn(tx):
        row = tx.get_member(member_id)
        if row is None:
            raise ApiError(404, "member_not_found")
        eff = {k: v for k, v in requested.items() if row[k] != v}
        if not eff:
            return 200, member_payload(row)
        if row["status"] == "closed":
            raise ApiError(409, "member_closed")
        if "tier" in eff and not tier_transition_allowed(row["tier"], eff["tier"]):
            raise ApiError(422, "invalid_tier_transition")
        if "status" in eff and not status_transition_allowed(row["status"], eff["status"]):
            raise ApiError(422, "invalid_status_transition")
        changes = {**eff, "updated_at": now_iso}
        tx.update_member(member_id, changes)
        updated = {**row, **changes}
        aid = _audit(
            tx,
            "member",
            member_id,
            "update",
            actor,
            {"changes": eff, "updated_at": now_iso},
            now_iso,
        )
        _outbox(
            tx,
            f"member:{member_id}:updated:{aid}",
            "member.updated",
            "member",
            member_id,
            {"member_id": member_id, "changes": sorted(eff.keys())},
            now_iso,
        )
        return 200, member_payload(updated)

    return store.write(fn)


def delete_member(store, actor: str | None, member_id: str) -> tuple[int, None]:
    actor = _clean_actor(actor)
    now_iso = clock.iso(clock.now())

    def fn(tx):
        row = tx.get_member(member_id)
        if row is None:
            raise ApiError(404, "member_not_found")
        if tx.active_leases_for_member(member_id):
            raise ApiError(409, "member_has_active_leases")
        tx.update_member(
            member_id, {"deleted_at": now_iso, "updated_at": now_iso}
        )
        _audit(tx, "member", member_id, "delete", actor, {"id": member_id}, now_iso)
        _outbox(
            tx,
            f"member:{member_id}:deleted",
            "member.deleted",
            "member",
            member_id,
            {"member_id": member_id},
            now_iso,
        )
        return 204, None

    return store.write(fn)


def create_lease(store, actor: str | None, body: dict) -> tuple[int, dict]:
    if not isinstance(body, dict):
        raise ApiError(422, "invalid_body")
    member_id = _a_str(body.get("member_id"), "invalid_member_id", 32)
    unit_count = _a_int(body.get("unit_count"), "invalid_unit_count", 1, MAX_UNITS)
    start = _parse_date(body.get("start_date"))
    end = _parse_date(body.get("end_date"))
    if end < start:
        raise ApiError(422, "invalid_period")
    if inclusive_days(start, end) > MAX_LEASE_DAYS:
        raise ApiError(422, "lease_too_long")
    billing_day = _a_int(body.get("billing_day"), "invalid_billing_day", 1, 28)
    start_iso = start.isoformat()
    end_iso = end.isoformat()
    actor = _clean_actor(actor)
    now_iso = clock.iso(clock.now())

    def fn(tx):
        member = tx.get_member(member_id)
        if member is None:
            raise ApiError(404, "member_not_found")
        if member["status"] != "active":
            raise ApiError(422, "member_not_active")
        if tx.overlapping_active_leases(member_id, start_iso, end_iso):
            raise ApiError(409, "lease_overlap")
        seq = tx.next_seq("lease")
        lid = f"L-{seq:06d}"
        row = {
            "id": lid,
            "member_id": member_id,
            "unit_count": unit_count,
            "start_date": start_iso,
            "end_date": end_iso,
            "billing_day": billing_day,
            "daily_rate_cents": TIER_RATES[member["tier"]],
            "status": "active",
            "created_at": now_iso,
            "updated_at": now_iso,
        }
        tx.insert_lease(row)
        _audit(tx, "lease", lid, "create", actor, lease_payload(row), now_iso)
        _outbox(
            tx,
            f"lease:{lid}:created",
            "lease.created",
            "lease",
            lid,
            {"lease_id": lid, "member_id": member_id},
            now_iso,
        )
        return 201, lease_payload(row)

    return store.write(fn)


def get_lease(store, lease_id: str) -> tuple[int, dict]:
    row = store.get_lease(lease_id)
    if row is None:
        raise ApiError(404, "lease_not_found")
    return 200, lease_payload(row)


def cancel_lease(store, actor: str | None, lease_id: str) -> tuple[int, dict]:
    actor = _clean_actor(actor)
    now_iso = clock.iso(clock.now())

    def fn(tx):
        row = tx.get_lease(lease_id)
        if row is None:
            raise ApiError(404, "lease_not_found")
        if row["status"] != "active":
            raise ApiError(409, "invalid_lease_state")
        if tx.invoices_for_lease(lease_id):
            raise ApiError(409, "lease_has_invoices")
        changes = {"status": "cancelled", "updated_at": now_iso}
        tx.update_lease(lease_id, changes)
        updated = {**row, **changes}
        _audit(
            tx,
            "lease",
            lease_id,
            "cancel",
            actor,
            {"id": lease_id, "status": "cancelled"},
            now_iso,
        )
        _outbox(
            tx,
            f"lease:{lease_id}:cancelled",
            "lease.cancelled",
            "lease",
            lease_id,
            {"lease_id": lease_id},
            now_iso,
        )
        return 200, lease_payload(updated)

    return store.write(fn)


def _period_breakdown(lease: dict, member: dict, ps: date, pe: date) -> dict:
    ps_iso = ps.isoformat()
    pe_iso = pe.isoformat()
    if not (lease["start_date"] <= ps_iso <= pe_iso <= lease["end_date"]):
        raise ApiError(422, "period_out_of_lease")
    days = inclusive_days(ps, pe)
    return amount_breakdown(
        lease["daily_rate_cents"], lease["unit_count"], days, member["tier"]
    )


def preview_lease(
    store, lease_id: str, period_start: str, period_end: str
) -> tuple[int, dict]:
    ps = _parse_date(period_start, "invalid_period")
    pe = _parse_date(period_end, "invalid_period")
    if pe < ps:
        raise ApiError(422, "invalid_period")
    lease = store.get_lease(lease_id)
    if lease is None:
        raise ApiError(404, "lease_not_found")
    member = store.get_member(lease["member_id"])
    if member is None:
        raise ApiError(404, "member_not_found")
    breakdown = _period_breakdown(lease, member, ps, pe)
    return 200, {
        "lease_id": lease_id,
        "member_tier": member["tier"],
        "period_start": ps.isoformat(),
        "period_end": pe.isoformat(),
        **breakdown,
    }


def _issue_tx(tx, actor, lease_id, ps_s, pe_s, today, now_iso):
    lease = tx.get_lease(lease_id)
    if lease is None:
        raise ApiError(404, "lease_not_found")
    if lease["status"] != "active":
        raise ApiError(409, "lease_not_active")
    member = tx.get_member(lease["member_id"])
    if member is None:
        raise ApiError(404, "member_not_found")
    if member["status"] != "active":
        raise ApiError(422, "member_not_active")
    if not (lease["start_date"] <= ps_s <= pe_s <= lease["end_date"]):
        raise ApiError(422, "period_out_of_lease")
    existing = tx.get_invoice_by_period(lease_id, ps_s, pe_s)
    if existing is not None:
        return 200, invoice_payload(existing)
    seq = tx.next_seq("invoice")
    iid = f"I-{seq:06d}"
    invoice_no = f"INV-{seq:06d}"
    days = inclusive_days(date.fromisoformat(ps_s), date.fromisoformat(pe_s))
    breakdown = amount_breakdown(
        lease["daily_rate_cents"], lease["unit_count"], days, member["tier"]
    )
    due_iso = next_billing_date(today, lease["billing_day"]).isoformat()
    row = {
        "id": iid,
        "invoice_no": invoice_no,
        "lease_id": lease_id,
        "member_id": lease["member_id"],
        "period_start": ps_s,
        "period_end": pe_s,
        "days": breakdown["days"],
        "subtotal_cents": breakdown["subtotal_cents"],
        "discount_cents": breakdown["discount_cents"],
        "amount_cents": breakdown["amount_cents"],
        "status": "open",
        "issued_at": now_iso,
        "due_date": due_iso,
        "paid_at": None,
        "created_at": now_iso,
        "updated_at": now_iso,
        "deleted_at": None,
    }
    tx.insert_invoice(row)
    _audit(tx, "invoice", iid, "issue", actor, invoice_payload(row), now_iso)
    _outbox(
        tx,
        f"invoice:{invoice_no}:issued",
        "invoice.issued",
        "invoice",
        iid,
        {
            "invoice_id": iid,
            "invoice_no": invoice_no,
            "lease_id": lease_id,
            "amount_cents": row["amount_cents"],
        },
        now_iso,
    )
    return 201, invoice_payload(row)


def issue_invoice(
    store, actor: str | None, lease_id: str, period_start: str, period_end: str
) -> tuple[int, dict]:
    ps = _parse_date(period_start, "invalid_period")
    pe = _parse_date(period_end, "invalid_period")
    if pe < ps:
        raise ApiError(422, "invalid_period")
    actor = _clean_actor(actor)
    now_dt = clock.now()
    now_iso = clock.iso(now_dt)
    today = now_dt.date()
    ps_s = ps.isoformat()
    pe_s = pe.isoformat()

    def fn(tx):
        return _issue_tx(tx, actor, lease_id, ps_s, pe_s, today, now_iso)

    try:
        return store.write(fn)
    except IntegrityError:
        existing = store.get_invoice_by_period(lease_id, ps_s, pe_s)
        if existing is not None:
            return 200, invoice_payload(existing)
        raise ApiError(500, "write_conflict")


def get_invoice(store, invoice_id: str) -> tuple[int, dict]:
    row = store.get_invoice(invoice_id)
    if row is None:
        raise ApiError(404, "invoice_not_found")
    return 200, invoice_payload(row)


def pay_invoice(store, actor: str | None, invoice_id: str) -> tuple[int, dict]:
    actor = _clean_actor(actor)
    now_iso = clock.iso(clock.now())

    def fn(tx):
        row = tx.get_invoice(invoice_id)
        if row is None:
            raise ApiError(404, "invoice_not_found")
        if row["status"] == "paid":
            return 200, invoice_payload(row)
        if row["status"] != "open":
            raise ApiError(409, "invalid_invoice_state")
        changes = {"status": "paid", "paid_at": now_iso, "updated_at": now_iso}
        tx.update_invoice(invoice_id, changes)
        updated = {**row, **changes}
        _audit(
            tx,
            "invoice",
            invoice_id,
            "pay",
            actor,
            {
                "id": invoice_id,
                "invoice_no": row["invoice_no"],
                "status": "paid",
                "paid_at": now_iso,
            },
            now_iso,
        )
        _outbox(
            tx,
            f"invoice:{row['invoice_no']}:paid",
            "invoice.paid",
            "invoice",
            invoice_id,
            {"invoice_id": invoice_id, "invoice_no": row["invoice_no"]},
            now_iso,
        )
        return 200, invoice_payload(updated)

    return store.write(fn)
