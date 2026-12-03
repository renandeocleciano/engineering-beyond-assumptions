"""Create transactional outbox tables for Experiment 006.

Revision ID: 006
Revises: 005
"""

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "006"
down_revision = "005"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "outbox_events",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("aggregate_type", sa.String(64), nullable=False),
        sa.Column("aggregate_id", sa.Uuid(), nullable=False),
        sa.Column("aggregate_version", sa.Integer(), nullable=False),
        sa.Column("event_type", sa.String(64), nullable=False),
        sa.Column("event_version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("payload", postgresql.JSONB(), nullable=False),
        sa.Column("status", sa.String(32), nullable=False, server_default="PENDING"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("available_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("claimed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("claim_owner", sa.String(64), nullable=True),
        sa.Column("claim_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("attempt_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column("published_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("correlation_id", sa.Uuid(), nullable=True),
        sa.Column("causation_id", sa.Uuid(), nullable=True),
        sa.UniqueConstraint(
            "aggregate_type",
            "aggregate_id",
            "event_type",
            name="uq_outbox_logical_event",
        ),
    )
    op.create_index(
        "ix_outbox_poll_eligible",
        "outbox_events",
        ["status", "available_at"],
    )
    op.create_index(
        "ix_outbox_claim_recovery",
        "outbox_events",
        ["status", "claim_expires_at"],
    )
    op.create_table(
        "outbox_publish_attempts",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("outbox_event_id", sa.Uuid(), nullable=False),
        sa.Column("attempt_number", sa.Integer(), nullable=False),
        sa.Column("relay_owner", sa.String(64), nullable=False),
        sa.Column("outcome", sa.String(32), nullable=False),
        sa.Column("detail", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index(
        "ix_outbox_publish_attempts_outbox_event_id",
        "outbox_publish_attempts",
        ["outbox_event_id"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_outbox_publish_attempts_outbox_event_id",
        table_name="outbox_publish_attempts",
    )
    op.drop_table("outbox_publish_attempts")
    op.drop_index("ix_outbox_claim_recovery", table_name="outbox_events")
    op.drop_index("ix_outbox_poll_eligible", table_name="outbox_events")
    op.drop_table("outbox_events")
