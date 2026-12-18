"""Durable release-control tables for Experiment 009."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import Boolean, DateTime, ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.types import Uuid

from app.db import Base


def _utcnow() -> datetime:
    return datetime.now(UTC)


class ReleaseCandidate(Base):
    __tablename__ = "release_candidates"
    __table_args__ = (
        UniqueConstraint(
            "candidate_id", "candidate_version", name="uq_release_candidate_id_version"
        ),
        UniqueConstraint("manifest_sha256", name="uq_release_candidate_manifest_sha"),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    candidate_id: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    candidate_version: Mapped[str] = mapped_column(String(64), nullable=False)
    candidate_kind: Mapped[str] = mapped_column(String(64), nullable=False)
    state: Mapped[str] = mapped_column(String(32), nullable=False, default="REGISTERED")
    manifest_json: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    manifest_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    policy_version: Mapped[str] = mapped_column(String(64), nullable=False)
    policy_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    baseline_candidate_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    lab_only: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)


class ReleaseTransition(Base):
    __tablename__ = "release_transitions"

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    candidate_pk: Mapped[UUID] = mapped_column(
        Uuid, ForeignKey("release_candidates.id"), nullable=False, index=True
    )
    from_state: Mapped[str] = mapped_column(String(32), nullable=False)
    to_state: Mapped[str] = mapped_column(String(32), nullable=False)
    actor: Mapped[str] = mapped_column(String(128), nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False, default="")
    policy_decision_json: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)
    evidence_snapshot_id: Mapped[UUID | None] = mapped_column(Uuid, nullable=True)
    approval_id: Mapped[UUID | None] = mapped_column(Uuid, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)


class ReleaseEvaluation(Base):
    __tablename__ = "release_evaluations"
    __table_args__ = (
        UniqueConstraint("run_id", name="uq_release_evaluation_run_id"),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    run_id: Mapped[str] = mapped_column(String(64), nullable=False)
    candidate_pk: Mapped[UUID] = mapped_column(
        Uuid, ForeignKey("release_candidates.id"), nullable=False, index=True
    )
    baseline_candidate_pk: Mapped[UUID | None] = mapped_column(Uuid, nullable=True)
    dataset_version: Mapped[str] = mapped_column(String(128), nullable=False)
    dataset_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    policy_version: Mapped[str] = mapped_column(String(64), nullable=False)
    policy_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="RUNNING")
    # RUNNING|COMPLETED|INCOMPLETE|FAILED
    evidence_kind: Mapped[str] = mapped_column(String(32), nullable=False, default="synthetic")
    # synthetic | real_model | mixed
    trial_count_expected: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    trial_count_completed: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    scorecard_json: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)
    comparison_json: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)
    policy_decision_json: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)
    evidence_sha256: Mapped[str | None] = mapped_column(String(64), nullable=True)
    error_class: Mapped[str | None] = mapped_column(String(64), nullable=True)
    error_detail: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class ReleaseEvaluationCell(Base):
    __tablename__ = "release_evaluation_cells"
    __table_args__ = (
        UniqueConstraint(
            "evaluation_id",
            "case_id",
            "trial_id",
            name="uq_release_evaluation_cell",
        ),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    evaluation_id: Mapped[UUID] = mapped_column(
        Uuid, ForeignKey("release_evaluations.id"), nullable=False, index=True
    )
    case_id: Mapped[str] = mapped_column(String(64), nullable=False)
    trial_id: Mapped[int] = mapped_column(Integer, nullable=False)
    risk_level: Mapped[str] = mapped_column(String(16), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="COMPLETED")
    result_json: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    score_json: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)


class ReleaseEvidenceSnapshot(Base):
    __tablename__ = "release_evidence_snapshots"
    __table_args__ = (UniqueConstraint("snapshot_sha256", name="uq_release_evidence_sha"),)

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    evaluation_id: Mapped[UUID] = mapped_column(
        Uuid, ForeignKey("release_evaluations.id"), nullable=False, index=True
    )
    snapshot_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    payload_json: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)


class ReleaseApproval(Base):
    __tablename__ = "release_approvals"

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    candidate_pk: Mapped[UUID] = mapped_column(
        Uuid, ForeignKey("release_candidates.id"), nullable=False, index=True
    )
    manifest_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    policy_version: Mapped[str] = mapped_column(String(64), nullable=False)
    policy_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    dataset_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    evidence_snapshot_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    approver_identity: Mapped[str] = mapped_column(String(128), nullable=False)
    approved_action: Mapped[str] = mapped_column(String(64), nullable=False, default="CANARY")
    expected_state: Mapped[str] = mapped_column(String(32), nullable=False, default="ELIGIBLE")
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="ACTIVE")
    # ACTIVE|USED|EXPIRED|INVALIDATED
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)


class ReleaseCanaryRun(Base):
    __tablename__ = "release_canary_runs"
    __table_args__ = (UniqueConstraint("run_id", name="uq_release_canary_run_id"),)

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    run_id: Mapped[str] = mapped_column(String(64), nullable=False)
    candidate_pk: Mapped[UUID] = mapped_column(
        Uuid, ForeignKey("release_candidates.id"), nullable=False, index=True
    )
    baseline_candidate_pk: Mapped[UUID | None] = mapped_column(Uuid, nullable=True)
    approval_id: Mapped[UUID | None] = mapped_column(Uuid, nullable=True)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="RUNNING")
    # RUNNING|PASSED|FAILED|ABORTED
    allocation_json: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    metrics_json: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    cells_json: Mapped[list[Any]] = mapped_column(JSONB, nullable=False, default=list)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class ReleaseRollback(Base):
    __tablename__ = "release_rollbacks"

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    candidate_pk: Mapped[UUID] = mapped_column(
        Uuid, ForeignKey("release_candidates.id"), nullable=False, index=True
    )
    previous_candidate_pk: Mapped[UUID | None] = mapped_column(Uuid, nullable=True)
    trigger: Mapped[str] = mapped_column(String(128), nullable=False)
    observed_violation: Mapped[str] = mapped_column(Text, nullable=False, default="")
    policy_json: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="COMPLETED")
    notes: Mapped[str] = mapped_column(
        Text,
        nullable=False,
        default="Rollback restores routing/config only; it does not undo financial effects.",
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)


class ReleaseActiveVersion(Base):
    """Singleton-ish active promoted configuration for the laboratory."""

    __tablename__ = "release_active_versions"
    __table_args__ = (UniqueConstraint("scope", name="uq_release_active_scope"),)

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    scope: Mapped[str] = mapped_column(String(64), nullable=False, default="lab.investigation")
    candidate_pk: Mapped[UUID | None] = mapped_column(Uuid, nullable=True)
    candidate_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    candidate_version: Mapped[str | None] = mapped_column(String(64), nullable=True)
    manifest_sha256: Mapped[str | None] = mapped_column(String(64), nullable=True)
    # Monotonic revision for compare-and-swap concurrent promotion safety.
    revision: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)
    updated_by: Mapped[str] = mapped_column(String(128), nullable=False, default="system")
