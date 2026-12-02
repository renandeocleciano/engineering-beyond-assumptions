"""Create Experiment 005 payment operation tables.

Revision ID: 004
Revises: 003
"""

import sqlalchemy as sa

from alembic import op

revision = "004"
down_revision = "003"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "payment_operations",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("scope", sa.String(64), nullable=False),
        sa.Column("idempotency_key", sa.String(128), nullable=False),
        sa.Column("request_fingerprint", sa.String(64), nullable=False),
        sa.Column("merchant_reference", sa.String(128), nullable=False),
        sa.Column("amount_minor", sa.Integer(), nullable=False),
        sa.Column("currency", sa.String(3), nullable=False),
        sa.Column("status", sa.String(32), nullable=False),
        sa.Column("provider_charge_id", sa.Uuid(), nullable=True),
        sa.Column("provider_status", sa.String(32), nullable=True),
        sa.Column("attempt_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column("last_attempt_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("next_reconciliation_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("reconciliation_attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("recovery_strategy", sa.String(64), nullable=False, server_default="none"),
        sa.Column("claim_owner", sa.String(64), nullable=True),
        sa.Column("claim_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("version", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("resolved_at", sa.DateTime(timezone=True), nullable=True),
        sa.UniqueConstraint("scope", "idempotency_key", name="uq_payment_scope_key"),
        sa.UniqueConstraint("merchant_reference", name="uq_payment_merchant_reference"),
    )
    op.create_index("ix_payment_operations_status", "payment_operations", ["status"])
    op.create_index(
        "ix_payment_operations_next_reconciliation_at",
        "payment_operations",
        ["next_reconciliation_at"],
    )

    op.create_table(
        "payment_observed_charges",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "payment_operation_id",
            sa.Uuid(),
            sa.ForeignKey("payment_operations.id"),
            nullable=False,
        ),
        sa.Column("provider_charge_id", sa.Uuid(), nullable=False),
        sa.Column("merchant_reference", sa.String(128), nullable=False),
        sa.Column("amount_minor", sa.Integer(), nullable=False),
        sa.Column("currency", sa.String(3), nullable=False),
        sa.Column("provider_status", sa.String(32), nullable=False),
        sa.Column("observed_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("source", sa.String(32), nullable=False),
        sa.UniqueConstraint(
            "payment_operation_id",
            "provider_charge_id",
            name="uq_payment_observed_charge",
        ),
    )
    op.create_index(
        "ix_payment_observed_charges_payment_operation_id",
        "payment_observed_charges",
        ["payment_operation_id"],
    )

    op.create_table(
        "payment_events",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "payment_operation_id",
            sa.Uuid(),
            sa.ForeignKey("payment_operations.id"),
            nullable=False,
        ),
        sa.Column("event_type", sa.String(64), nullable=False),
        sa.Column("detail", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index(
        "ix_payment_events_payment_operation_id",
        "payment_events",
        ["payment_operation_id"],
    )


def downgrade() -> None:
    op.drop_index("ix_payment_events_payment_operation_id", table_name="payment_events")
    op.drop_table("payment_events")
    op.drop_index(
        "ix_payment_observed_charges_payment_operation_id",
        table_name="payment_observed_charges",
    )
    op.drop_table("payment_observed_charges")
    op.drop_index("ix_payment_operations_next_reconciliation_at", table_name="payment_operations")
    op.drop_index("ix_payment_operations_status", table_name="payment_operations")
    op.drop_table("payment_operations")
