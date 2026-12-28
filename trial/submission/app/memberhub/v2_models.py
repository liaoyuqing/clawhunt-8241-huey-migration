"""SQLAlchemy models for the v2 PostgreSQL store.

Typed columns: text ids, integer/bigint cents, DATE for calendar dates and
TIMESTAMPTZ (UTC, second precision) for timestamps. Constraint names match v1.
"""
from __future__ import annotations

from datetime import date, datetime

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKeyConstraint,
    Index,
    Integer,
    Text,
    text,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class V2Base(DeclarativeBase):
    pass


class Member(V2Base):
    __tablename__ = "members"
    __table_args__ = (
        CheckConstraint("tier IN ('silver','gold','platinum')", name="ck_members_tier"),
        CheckConstraint("status IN ('active','suspended','closed')", name="ck_members_status"),
        CheckConstraint(
            "seat_limit >= 1 AND seat_limit <= 500", name="ck_members_seat_limit"
        ),
    )
    id: Mapped[str] = mapped_column(Text, primary_key=True)
    name: Mapped[str] = mapped_column(Text, nullable=False)
    tier: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(Text, nullable=False)
    seat_limit: Mapped[int] = mapped_column(Integer, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class Lease(V2Base):
    __tablename__ = "leases"
    __table_args__ = (
        ForeignKeyConstraint(["member_id"], ["members.id"], name="fk_leases_member"),
        CheckConstraint(
            "status IN ('active','ended','cancelled')", name="ck_leases_status"
        ),
        CheckConstraint("unit_count >= 1 AND unit_count <= 100", name="ck_leases_units"),
        CheckConstraint(
            "billing_day >= 1 AND billing_day <= 28", name="ck_leases_billing_day"
        ),
        CheckConstraint("daily_rate_cents >= 0", name="ck_leases_rate"),
        CheckConstraint("end_date >= start_date", name="ck_leases_dates"),
        Index("ix_leases_member", "member_id"),
    )
    id: Mapped[str] = mapped_column(Text, primary_key=True)
    member_id: Mapped[str] = mapped_column(Text, nullable=False)
    unit_count: Mapped[int] = mapped_column(Integer, nullable=False)
    start_date: Mapped[date] = mapped_column(Date, nullable=False)
    end_date: Mapped[date] = mapped_column(Date, nullable=False)
    billing_day: Mapped[int] = mapped_column(Integer, nullable=False)
    daily_rate_cents: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class Invoice(V2Base):
    __tablename__ = "invoices"
    __table_args__ = (
        ForeignKeyConstraint(["lease_id"], ["leases.id"], name="fk_invoices_lease"),
        ForeignKeyConstraint(["member_id"], ["members.id"], name="fk_invoices_member"),
        CheckConstraint("status IN ('open','paid','void')", name="ck_invoices_status"),
        CheckConstraint("amount_cents >= 0", name="ck_invoices_amount"),
        CheckConstraint("subtotal_cents >= 0", name="ck_invoices_subtotal"),
        CheckConstraint("discount_cents >= 0", name="ck_invoices_discount"),
        CheckConstraint("days >= 1", name="ck_invoices_days"),
        CheckConstraint("period_end >= period_start", name="ck_invoices_period"),
        Index(
            "uq_invoices_live_period",
            "lease_id",
            "period_start",
            "period_end",
            unique=True,
            postgresql_where=text("deleted_at IS NULL"),
        ),
        Index(
            "uq_invoices_number_live",
            "invoice_no",
            unique=True,
            postgresql_where=text("deleted_at IS NULL"),
        ),
        Index("ix_invoices_lease", "lease_id"),
        Index("ix_invoices_member", "member_id"),
    )
    id: Mapped[str] = mapped_column(Text, primary_key=True)
    invoice_no: Mapped[str] = mapped_column(Text, nullable=False)
    lease_id: Mapped[str] = mapped_column(Text, nullable=False)
    member_id: Mapped[str] = mapped_column(Text, nullable=False)
    period_start: Mapped[date] = mapped_column(Date, nullable=False)
    period_end: Mapped[date] = mapped_column(Date, nullable=False)
    days: Mapped[int] = mapped_column(Integer, nullable=False)
    subtotal_cents: Mapped[int] = mapped_column(BigInteger, nullable=False)
    discount_cents: Mapped[int] = mapped_column(BigInteger, nullable=False)
    amount_cents: Mapped[int] = mapped_column(BigInteger, nullable=False)
    status: Mapped[str] = mapped_column(Text, nullable=False)
    issued_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    due_date: Mapped[date] = mapped_column(Date, nullable=False)
    paid_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class AuditEvent(V2Base):
    __tablename__ = "audit_events"
    __table_args__ = (Index("ix_audit_entity", "entity_type", "entity_id"),)
    id: Mapped[str] = mapped_column(Text, primary_key=True)
    entity_type: Mapped[str] = mapped_column(Text, nullable=False)
    entity_id: Mapped[str] = mapped_column(Text, nullable=False)
    action: Mapped[str] = mapped_column(Text, nullable=False)
    actor: Mapped[str] = mapped_column(Text, nullable=False)
    payload: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class OutboxEvent(V2Base):
    __tablename__ = "outbox_events"
    __table_args__ = (
        Index("uq_outbox_dedupe", "dedupe_key", unique=True),
        Index("ix_outbox_aggregate", "aggregate_type", "aggregate_id"),
    )
    id: Mapped[str] = mapped_column(Text, primary_key=True)
    dedupe_key: Mapped[str] = mapped_column(Text, nullable=False)
    topic: Mapped[str] = mapped_column(Text, nullable=False)
    aggregate_type: Mapped[str] = mapped_column(Text, nullable=False)
    aggregate_id: Mapped[str] = mapped_column(Text, nullable=False)
    payload: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class Counter(V2Base):
    __tablename__ = "counters"
    name: Mapped[str] = mapped_column(Text, primary_key=True)
    value: Mapped[int] = mapped_column(Integer, nullable=False)
