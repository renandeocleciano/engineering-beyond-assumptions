"""Bind approvals to policy/dataset SHA; add active-version revision for CAS.

Revision ID: 009
Revises: 008
"""

import sqlalchemy as sa

from alembic import op

revision = "009"
down_revision = "008"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "release_approvals",
        sa.Column("policy_sha256", sa.String(64), nullable=True),
    )
    op.add_column(
        "release_approvals",
        sa.Column("dataset_sha256", sa.String(64), nullable=True),
    )
    # Backfill existing rows from related candidates where possible is not required
    # for laboratory remediation; new approvals always populate these fields.
    op.execute(
        "UPDATE release_approvals SET policy_sha256 = repeat('0', 64) "
        "WHERE policy_sha256 IS NULL"
    )
    op.execute(
        "UPDATE release_approvals SET dataset_sha256 = repeat('0', 64) "
        "WHERE dataset_sha256 IS NULL"
    )
    op.alter_column("release_approvals", "policy_sha256", nullable=False)
    op.alter_column("release_approvals", "dataset_sha256", nullable=False)

    op.add_column(
        "release_active_versions",
        sa.Column("revision", sa.Integer(), nullable=False, server_default="0"),
    )
    op.add_column(
        "release_active_versions",
        sa.Column("manifest_sha256", sa.String(64), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("release_active_versions", "manifest_sha256")
    op.drop_column("release_active_versions", "revision")
    op.drop_column("release_approvals", "dataset_sha256")
    op.drop_column("release_approvals", "policy_sha256")
