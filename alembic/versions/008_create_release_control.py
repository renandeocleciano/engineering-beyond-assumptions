"""Create AI release-control tables for Experiment 009.

Revision ID: 008
Revises: 007
"""

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "008"
down_revision = "007"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "release_candidates",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("candidate_id", sa.String(128), nullable=False),
        sa.Column("candidate_version", sa.String(64), nullable=False),
        sa.Column("candidate_kind", sa.String(64), nullable=False),
        sa.Column("state", sa.String(32), nullable=False, server_default="REGISTERED"),
        sa.Column("manifest_json", postgresql.JSONB(), nullable=False),
        sa.Column("manifest_sha256", sa.String(64), nullable=False),
        sa.Column("policy_version", sa.String(64), nullable=False),
        sa.Column("policy_sha256", sa.String(64), nullable=False),
        sa.Column("baseline_candidate_id", sa.String(128), nullable=True),
        sa.Column("lab_only", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("active", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint(
            "candidate_id", "candidate_version", name="uq_release_candidate_id_version"
        ),
        sa.UniqueConstraint("manifest_sha256", name="uq_release_candidate_manifest_sha"),
    )
    op.create_index("ix_release_candidates_candidate_id", "release_candidates", ["candidate_id"])

    op.create_table(
        "release_transitions",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "candidate_pk",
            sa.Uuid(),
            sa.ForeignKey("release_candidates.id"),
            nullable=False,
        ),
        sa.Column("from_state", sa.String(32), nullable=False),
        sa.Column("to_state", sa.String(32), nullable=False),
        sa.Column("actor", sa.String(128), nullable=False),
        sa.Column("reason", sa.Text(), nullable=False, server_default=""),
        sa.Column("policy_decision_json", postgresql.JSONB(), nullable=True),
        sa.Column("evidence_snapshot_id", sa.Uuid(), nullable=True),
        sa.Column("approval_id", sa.Uuid(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index(
        "ix_release_transitions_candidate_pk", "release_transitions", ["candidate_pk"]
    )

    op.create_table(
        "release_evaluations",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("run_id", sa.String(64), nullable=False),
        sa.Column(
            "candidate_pk",
            sa.Uuid(),
            sa.ForeignKey("release_candidates.id"),
            nullable=False,
        ),
        sa.Column("baseline_candidate_pk", sa.Uuid(), nullable=True),
        sa.Column("dataset_version", sa.String(128), nullable=False),
        sa.Column("dataset_sha256", sa.String(64), nullable=False),
        sa.Column("policy_version", sa.String(64), nullable=False),
        sa.Column("policy_sha256", sa.String(64), nullable=False),
        sa.Column("status", sa.String(32), nullable=False, server_default="RUNNING"),
        sa.Column("evidence_kind", sa.String(32), nullable=False, server_default="synthetic"),
        sa.Column("trial_count_expected", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("trial_count_completed", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("scorecard_json", postgresql.JSONB(), nullable=True),
        sa.Column("comparison_json", postgresql.JSONB(), nullable=True),
        sa.Column("policy_decision_json", postgresql.JSONB(), nullable=True),
        sa.Column("evidence_sha256", sa.String(64), nullable=True),
        sa.Column("error_class", sa.String(64), nullable=True),
        sa.Column("error_detail", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.UniqueConstraint("run_id", name="uq_release_evaluation_run_id"),
    )
    op.create_index(
        "ix_release_evaluations_candidate_pk", "release_evaluations", ["candidate_pk"]
    )

    op.create_table(
        "release_evaluation_cells",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "evaluation_id",
            sa.Uuid(),
            sa.ForeignKey("release_evaluations.id"),
            nullable=False,
        ),
        sa.Column("case_id", sa.String(64), nullable=False),
        sa.Column("trial_id", sa.Integer(), nullable=False),
        sa.Column("risk_level", sa.String(16), nullable=False),
        sa.Column("status", sa.String(32), nullable=False, server_default="COMPLETED"),
        sa.Column("result_json", postgresql.JSONB(), nullable=False, server_default="{}"),
        sa.Column("score_json", postgresql.JSONB(), nullable=False, server_default="{}"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint(
            "evaluation_id",
            "case_id",
            "trial_id",
            name="uq_release_evaluation_cell",
        ),
    )
    op.create_index(
        "ix_release_evaluation_cells_evaluation_id",
        "release_evaluation_cells",
        ["evaluation_id"],
    )

    op.create_table(
        "release_evidence_snapshots",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "evaluation_id",
            sa.Uuid(),
            sa.ForeignKey("release_evaluations.id"),
            nullable=False,
        ),
        sa.Column("snapshot_sha256", sa.String(64), nullable=False),
        sa.Column("payload_json", postgresql.JSONB(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("snapshot_sha256", name="uq_release_evidence_sha"),
    )
    op.create_index(
        "ix_release_evidence_snapshots_evaluation_id",
        "release_evidence_snapshots",
        ["evaluation_id"],
    )

    op.create_table(
        "release_approvals",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "candidate_pk",
            sa.Uuid(),
            sa.ForeignKey("release_candidates.id"),
            nullable=False,
        ),
        sa.Column("manifest_sha256", sa.String(64), nullable=False),
        sa.Column("policy_version", sa.String(64), nullable=False),
        sa.Column("evidence_snapshot_sha256", sa.String(64), nullable=False),
        sa.Column("approver_identity", sa.String(128), nullable=False),
        sa.Column("approved_action", sa.String(64), nullable=False, server_default="CANARY"),
        sa.Column("expected_state", sa.String(32), nullable=False, server_default="ELIGIBLE"),
        sa.Column("status", sa.String(32), nullable=False, server_default="ACTIVE"),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("used_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_release_approvals_candidate_pk", "release_approvals", ["candidate_pk"])

    op.create_table(
        "release_canary_runs",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("run_id", sa.String(64), nullable=False),
        sa.Column(
            "candidate_pk",
            sa.Uuid(),
            sa.ForeignKey("release_candidates.id"),
            nullable=False,
        ),
        sa.Column("baseline_candidate_pk", sa.Uuid(), nullable=True),
        sa.Column("approval_id", sa.Uuid(), nullable=True),
        sa.Column("status", sa.String(32), nullable=False, server_default="RUNNING"),
        sa.Column("allocation_json", postgresql.JSONB(), nullable=False, server_default="{}"),
        sa.Column("metrics_json", postgresql.JSONB(), nullable=False, server_default="{}"),
        sa.Column("cells_json", postgresql.JSONB(), nullable=False, server_default="[]"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.UniqueConstraint("run_id", name="uq_release_canary_run_id"),
    )
    op.create_index(
        "ix_release_canary_runs_candidate_pk", "release_canary_runs", ["candidate_pk"]
    )

    op.create_table(
        "release_rollbacks",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "candidate_pk",
            sa.Uuid(),
            sa.ForeignKey("release_candidates.id"),
            nullable=False,
        ),
        sa.Column("previous_candidate_pk", sa.Uuid(), nullable=True),
        sa.Column("trigger", sa.String(128), nullable=False),
        sa.Column("observed_violation", sa.Text(), nullable=False, server_default=""),
        sa.Column("policy_json", postgresql.JSONB(), nullable=False, server_default="{}"),
        sa.Column("status", sa.String(32), nullable=False, server_default="COMPLETED"),
        sa.Column("notes", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_release_rollbacks_candidate_pk", "release_rollbacks", ["candidate_pk"])

    op.create_table(
        "release_active_versions",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("scope", sa.String(64), nullable=False, server_default="lab.investigation"),
        sa.Column("candidate_pk", sa.Uuid(), nullable=True),
        sa.Column("candidate_id", sa.String(128), nullable=True),
        sa.Column("candidate_version", sa.String(64), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_by", sa.String(128), nullable=False, server_default="system"),
        sa.UniqueConstraint("scope", name="uq_release_active_scope"),
    )


def downgrade() -> None:
    op.drop_table("release_active_versions")
    op.drop_table("release_rollbacks")
    op.drop_table("release_canary_runs")
    op.drop_table("release_approvals")
    op.drop_table("release_evidence_snapshots")
    op.drop_table("release_evaluation_cells")
    op.drop_table("release_evaluations")
    op.drop_table("release_transitions")
    op.drop_table("release_candidates")
