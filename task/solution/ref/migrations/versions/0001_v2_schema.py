"""v2 PostgreSQL schema: typed columns, constraints, partial unique indexes."""
from alembic import op
import sqlalchemy as sa

revision = "0001_v2_schema"
down_revision = None
branch_labels = None
depends_on = None

TS = sa.TIMESTAMP(timezone=True)


def upgrade() -> None:
    op.create_table(
        "members",
        sa.Column("id", sa.Text, primary_key=True),
        sa.Column("name", sa.Text, nullable=False),
        sa.Column("tier", sa.Text, nullable=False),
        sa.Column("status", sa.Text, nullable=False),
        sa.Column("seat_limit", sa.Integer, nullable=False),
        sa.Column("created_at", TS, nullable=False),
        sa.Column("updated_at", TS, nullable=False),
        sa.Column("deleted_at", TS, nullable=True),
        sa.CheckConstraint("tier IN ('silver','gold','platinum')", name="ck_members_tier"),
        sa.CheckConstraint("status IN ('active','suspended','closed')", name="ck_members_status"),
        sa.CheckConstraint("seat_limit >= 1 AND seat_limit <= 500", name="ck_members_seat_limit"),
    )
    op.create_table(
        "leases",
        sa.Column("id", sa.Text, primary_key=True),
        sa.Column("member_id", sa.Text, sa.ForeignKey("members.id"), nullable=False),
        sa.Column("unit_count", sa.Integer, nullable=False),
        sa.Column("start_date", sa.Date, nullable=False),
        sa.Column("end_date", sa.Date, nullable=False),
        sa.Column("billing_day", sa.Integer, nullable=False),
        sa.Column("daily_rate_cents", sa.Integer, nullable=False),
        sa.Column("status", sa.Text, nullable=False),
        sa.Column("created_at", TS, nullable=False),
        sa.Column("updated_at", TS, nullable=False),
        sa.CheckConstraint("status IN ('active','ended','cancelled')", name="ck_leases_status"),
        sa.CheckConstraint("unit_count >= 1 AND unit_count <= 100", name="ck_leases_units"),
        sa.CheckConstraint("billing_day >= 1 AND billing_day <= 28", name="ck_leases_billing_day"),
        sa.CheckConstraint("daily_rate_cents >= 0", name="ck_leases_rate"),
        sa.CheckConstraint("end_date >= start_date", name="ck_leases_dates"),
    )
    op.create_index("ix_leases_member", "leases", ["member_id"])
    op.create_table(
        "invoices",
        sa.Column("id", sa.Text, primary_key=True),
        sa.Column("invoice_no", sa.Text, nullable=False),
        sa.Column("lease_id", sa.Text, sa.ForeignKey("leases.id"), nullable=False),
        sa.Column("member_id", sa.Text, sa.ForeignKey("members.id"), nullable=False),
        sa.Column("period_start", sa.Date, nullable=False),
        sa.Column("period_end", sa.Date, nullable=False),
        sa.Column("days", sa.Integer, nullable=False),
        sa.Column("subtotal_cents", sa.BigInteger, nullable=False),
        sa.Column("discount_cents", sa.BigInteger, nullable=False),
        sa.Column("amount_cents", sa.BigInteger, nullable=False),
        sa.Column("status", sa.Text, nullable=False),
        sa.Column("issued_at", TS, nullable=False),
        sa.Column("due_date", sa.Date, nullable=False),
        sa.Column("paid_at", TS, nullable=True),
        sa.Column("created_at", TS, nullable=False),
        sa.Column("updated_at", TS, nullable=False),
        sa.Column("deleted_at", TS, nullable=True),
        sa.CheckConstraint("status IN ('open','paid','void')", name="ck_invoices_status"),
        sa.CheckConstraint("amount_cents >= 0", name="ck_invoices_amount"),
        sa.CheckConstraint("subtotal_cents >= 0", name="ck_invoices_subtotal"),
        sa.CheckConstraint("discount_cents >= 0", name="ck_invoices_discount"),
        sa.CheckConstraint("days >= 1", name="ck_invoices_days"),
        sa.CheckConstraint("period_end >= period_start", name="ck_invoices_period"),
    )
    op.create_index(
        "uq_invoices_live_period", "invoices", ["lease_id", "period_start", "period_end"],
        unique=True, postgresql_where=sa.text("deleted_at IS NULL"),
    )
    op.create_index(
        "uq_invoices_number_live", "invoices", ["invoice_no"],
        unique=True, postgresql_where=sa.text("deleted_at IS NULL"),
    )
    op.create_index("ix_invoices_lease", "invoices", ["lease_id"])
    op.create_index("ix_invoices_member", "invoices", ["member_id"])
    op.create_table(
        "audit_events",
        sa.Column("id", sa.Text, primary_key=True),
        sa.Column("entity_type", sa.Text, nullable=False),
        sa.Column("entity_id", sa.Text, nullable=False),
        sa.Column("action", sa.Text, nullable=False),
        sa.Column("actor", sa.Text, nullable=False),
        sa.Column("payload", sa.Text, nullable=False),
        sa.Column("created_at", TS, nullable=False),
    )
    op.create_index("ix_audit_entity", "audit_events", ["entity_type", "entity_id"])
    op.create_table(
        "outbox_events",
        sa.Column("id", sa.Text, primary_key=True),
        sa.Column("dedupe_key", sa.Text, nullable=False),
        sa.Column("topic", sa.Text, nullable=False),
        sa.Column("aggregate_type", sa.Text, nullable=False),
        sa.Column("aggregate_id", sa.Text, nullable=False),
        sa.Column("payload", sa.Text, nullable=False),
        sa.Column("created_at", TS, nullable=False),
        sa.Column("published_at", TS, nullable=True),
    )
    op.create_index("uq_outbox_dedupe", "outbox_events", ["dedupe_key"], unique=True)
    op.create_index("ix_outbox_aggregate", "outbox_events", ["aggregate_type", "aggregate_id"])
    op.create_table(
        "counters",
        sa.Column("name", sa.Text, primary_key=True),
        sa.Column("value", sa.Integer, nullable=False),
    )


def downgrade() -> None:
    op.drop_table("counters")
    op.drop_table("outbox_events")
    op.drop_table("audit_events")
    op.drop_table("invoices")
    op.drop_table("leases")
    op.drop_table("members")
