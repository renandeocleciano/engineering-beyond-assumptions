"""Submission attempts and external discrepancy status for Exp005 remediation.

Revision ID: 005
Revises: 004
"""

import sqlalchemy as sa

from alembic import op

revision = "005"
down_revision = "004"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "payment_operations",
        sa.Column(
            "external_discrepancy_status",
            sa.String(32),
            nullable=False,
            server_default="none",
        ),
    )
    op.create_table(
        "payment_submission_attempts",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "payment_operation_id",
            sa.Uuid(),
            sa.ForeignKey("payment_operations.id"),
            nullable=False,
        ),
        sa.Column("attempt_number", sa.Integer(), nullable=False),
        sa.Column("claim_owner", sa.String(64), nullable=False),
        sa.Column("status", sa.String(32), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("dispatched_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("provider_charge_id", sa.Uuid(), nullable=True),
        sa.Column("lab_explicit_resubmit", sa.Boolean(), nullable=False, server_default="false"),
        sa.UniqueConstraint(
            "payment_operation_id",
            "attempt_number",
            name="uq_payment_submission_attempt_number",
        ),
    )
    op.create_index(
        "ix_payment_submission_attempts_payment_operation_id",
        "payment_submission_attempts",
        ["payment_operation_id"],
    )
    op.create_table(
        "payment_external_discrepancies",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "payment_operation_id",
            sa.Uuid(),
            sa.ForeignKey("payment_operations.id"),
            nullable=False,
        ),
        sa.Column("merchant_reference", sa.String(128), nullable=False),
        sa.Column("observed_charge_count", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(32), nullable=False, server_default="open"),
        sa.Column("detail", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index(
        "uq_payment_open_external_discrepancy",
        "payment_external_discrepancies",
        ["payment_operation_id"],
        unique=True,
        postgresql_where=sa.text("status = 'open'"),
    )
    op.create_index(
        "ix_payment_external_discrepancies_payment_operation_id",
        "payment_external_discrepancies",
        ["payment_operation_id"],
    )


def downgrade() -> None:
    op.drop_index(
        "uq_payment_open_external_discrepancy",
        table_name="payment_external_discrepancies",
    )
    op.drop_index(
        "ix_payment_external_discrepancies_payment_operation_id",
        table_name="payment_external_discrepancies",
    )
    op.drop_table("payment_external_discrepancies")
    op.drop_index(
        "ix_payment_submission_attempts_payment_operation_id",
        table_name="payment_submission_attempts",
    )
    op.drop_table("payment_submission_attempts")
    op.drop_column("payment_operations", "external_discrepancy_status")
