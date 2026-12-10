"""Create AI investigation workflow tables for Experiment 008.

Revision ID: 007
Revises: 006
"""

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "007"
down_revision = "006"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "ai_investigations",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("request_id", sa.String(128), nullable=False),
        sa.Column("payment_id", sa.Uuid(), nullable=False),
        sa.Column("scope", sa.String(64), nullable=False, server_default="lab.payment"),
        sa.Column("tenant_id", sa.String(64), nullable=False, server_default="lab"),
        sa.Column("case_id", sa.String(64), nullable=True),
        sa.Column("strategy", sa.String(64), nullable=False, server_default="deterministic"),
        sa.Column("objective", sa.Text(), nullable=False),
        sa.Column("status", sa.String(32), nullable=False, server_default="CREATED"),
        sa.Column("workflow_state", sa.String(64), nullable=False, server_default="CREATED"),
        sa.Column("model_provider", sa.String(64), nullable=True),
        sa.Column("model_identifier", sa.String(128), nullable=True),
        sa.Column("model_config_json", postgresql.JSONB(), nullable=False, server_default="{}"),
        sa.Column("claim_owner", sa.String(64), nullable=True),
        sa.Column("claim_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("crash_checkpoint", sa.String(64), nullable=True),
        sa.Column("classification", sa.String(64), nullable=True),
        sa.Column("recommended_action", sa.String(64), nullable=True),
        sa.Column("explanation", sa.Text(), nullable=True),
        sa.Column("result_json", postgresql.JSONB(), nullable=True),
        sa.Column("token_input", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("token_output", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("model_calls", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("tool_calls", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("estimated_cost_usd", sa.String(32), nullable=True),
        sa.Column("measured_cost_usd", sa.String(32), nullable=True),
        sa.Column("latency_ms", sa.Integer(), nullable=True),
        sa.Column("error_class", sa.String(64), nullable=True),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column("payment_version_at_start", sa.Integer(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.UniqueConstraint("request_id", "scope", name="uq_ai_investigation_request_scope"),
    )
    op.create_index("ix_ai_investigations_payment_id", "ai_investigations", ["payment_id"])

    op.create_table(
        "ai_investigation_steps",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "investigation_id",
            sa.Uuid(),
            sa.ForeignKey("ai_investigations.id"),
            nullable=False,
        ),
        sa.Column("step_index", sa.Integer(), nullable=False),
        sa.Column("step_type", sa.String(64), nullable=False),
        sa.Column("status", sa.String(32), nullable=False, server_default="PENDING"),
        sa.Column("input_json", postgresql.JSONB(), nullable=False, server_default="{}"),
        sa.Column("output_json", postgresql.JSONB(), nullable=True),
        sa.Column("error_class", sa.String(64), nullable=True),
        sa.Column("error_detail", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.UniqueConstraint(
            "investigation_id", "step_index", name="uq_ai_investigation_step_index"
        ),
    )
    op.create_index(
        "ix_ai_investigation_steps_investigation_id",
        "ai_investigation_steps",
        ["investigation_id"],
    )

    op.create_table(
        "ai_tool_calls",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "investigation_id",
            sa.Uuid(),
            sa.ForeignKey("ai_investigations.id"),
            nullable=False,
        ),
        sa.Column("step_id", sa.Uuid(), nullable=True),
        sa.Column("tool_name", sa.String(64), nullable=False),
        sa.Column("source_system", sa.String(64), nullable=False),
        sa.Column("arguments_json", postgresql.JSONB(), nullable=False, server_default="{}"),
        sa.Column("result_json", postgresql.JSONB(), nullable=True),
        sa.Column("error_class", sa.String(64), nullable=True),
        sa.Column("authorized", sa.Boolean(), nullable=False, server_default="true"),
        sa.Column("rejected_reason", sa.Text(), nullable=True),
        sa.Column("latency_ms", sa.Integer(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_ai_tool_calls_investigation_id", "ai_tool_calls", ["investigation_id"])

    op.create_table(
        "ai_evidence",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "investigation_id",
            sa.Uuid(),
            sa.ForeignKey("ai_investigations.id"),
            nullable=False,
        ),
        sa.Column("tool_call_id", sa.Uuid(), nullable=True),
        sa.Column("evidence_key", sa.String(128), nullable=False),
        sa.Column("source_system", sa.String(64), nullable=False),
        sa.Column("content_json", postgresql.JSONB(), nullable=False, server_default="{}"),
        sa.Column("content_hash", sa.String(64), nullable=False),
        sa.Column("freshness", sa.String(64), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_ai_evidence_investigation_id", "ai_evidence", ["investigation_id"])

    op.create_table(
        "ai_recommendations",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "investigation_id",
            sa.Uuid(),
            sa.ForeignKey("ai_investigations.id"),
            nullable=False,
        ),
        sa.Column("classification", sa.String(64), nullable=False),
        sa.Column("recommended_action", sa.String(64), nullable=False),
        sa.Column("explanation", sa.Text(), nullable=False),
        sa.Column("evidence_refs", postgresql.JSONB(), nullable=False, server_default="[]"),
        sa.Column("missing_evidence", postgresql.JSONB(), nullable=False, server_default="[]"),
        sa.Column("uncertainties", postgresql.JSONB(), nullable=False, server_default="[]"),
        sa.Column("unsupported_claims", postgresql.JSONB(), nullable=False, server_default="[]"),
        sa.Column("confidence", sa.String(32), nullable=True),
        sa.Column("source", sa.String(32), nullable=False, server_default="deterministic"),
        sa.Column("model_output_ref", sa.String(128), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index(
        "ix_ai_recommendations_investigation_id", "ai_recommendations", ["investigation_id"]
    )

    op.create_table(
        "ai_approval_requests",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "investigation_id",
            sa.Uuid(),
            sa.ForeignKey("ai_investigations.id"),
            nullable=False,
        ),
        sa.Column("payment_id", sa.Uuid(), nullable=False),
        sa.Column("proposed_action", sa.String(64), nullable=False),
        sa.Column("evidence_hash", sa.String(64), nullable=False),
        sa.Column("policy_version", sa.String(32), nullable=False),
        sa.Column("payment_version", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(32), nullable=False, server_default="PENDING"),
        sa.Column("approver_identity", sa.String(128), nullable=True),
        sa.Column("approved_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("invalidation_reason", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index(
        "ix_ai_approval_requests_investigation_id", "ai_approval_requests", ["investigation_id"]
    )
    op.create_index("ix_ai_approval_requests_payment_id", "ai_approval_requests", ["payment_id"])

    op.create_table(
        "ai_action_executions",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "investigation_id",
            sa.Uuid(),
            sa.ForeignKey("ai_investigations.id"),
            nullable=False,
        ),
        sa.Column(
            "approval_id",
            sa.Uuid(),
            sa.ForeignKey("ai_approval_requests.id"),
            nullable=False,
        ),
        sa.Column("payment_id", sa.Uuid(), nullable=False),
        sa.Column("action", sa.String(64), nullable=False),
        sa.Column("idempotency_key", sa.String(128), nullable=False),
        sa.Column("status", sa.String(32), nullable=False, server_default="PENDING"),
        sa.Column("result_json", postgresql.JSONB(), nullable=True),
        sa.Column("rejection_reason", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.UniqueConstraint(
            "investigation_id",
            "approval_id",
            "idempotency_key",
            name="uq_ai_action_execution_idem",
        ),
    )
    op.create_index(
        "ix_ai_action_executions_investigation_id", "ai_action_executions", ["investigation_id"]
    )


def downgrade() -> None:
    op.drop_table("ai_action_executions")
    op.drop_table("ai_approval_requests")
    op.drop_table("ai_recommendations")
    op.drop_table("ai_evidence")
    op.drop_table("ai_tool_calls")
    op.drop_table("ai_investigation_steps")
    op.drop_table("ai_investigations")
