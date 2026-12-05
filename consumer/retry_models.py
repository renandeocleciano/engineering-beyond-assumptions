"""Durable retry / recovery tables in the consumer database (Exp007)."""

from __future__ import annotations

from datetime import UTC, datetime
from enum import StrEnum
from uuid import UUID, uuid4

from sqlalchemy import DateTime, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.types import Uuid

from consumer.db import ConsumerBase


def _utcnow() -> datetime:
    return datetime.now(UTC)


class RetryState(StrEnum):
    READY = "READY"
    SCHEDULED = "SCHEDULED"
    CLAIMED = "CLAIMED"
    COMPLETED = "COMPLETED"
    EXHAUSTED = "EXHAUSTED"
    PARKED = "PARKED"
    UNKNOWN = "UNKNOWN"


class RetryWork(ConsumerBase):
    __tablename__ = "retry_work"
    __table_args__ = (
        UniqueConstraint("operation_id", name="uq_retry_work_operation"),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    operation_id: Mapped[UUID] = mapped_column(Uuid, nullable=False)
    event_id: Mapped[UUID] = mapped_column(Uuid, nullable=False, index=True)
    aggregate_id: Mapped[UUID] = mapped_column(Uuid, nullable=False, index=True)
    aggregate_version: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    state: Mapped[str] = mapped_column(String(32), nullable=False, default=RetryState.READY.value)
    attempt_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    first_failure_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    last_failure_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    next_attempt_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    deadline_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    failure_class: Mapped[str | None] = mapped_column(String(64), nullable=True)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    claim_owner: Mapped[str | None] = mapped_column(String(64), nullable=True)
    claim_expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    amount_minor: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    currency: Mapped[str] = mapped_column(String(3), nullable=False, default="USD")
    payment_id: Mapped[UUID] = mapped_column(Uuid, nullable=False)
    strategy: Mapped[str] = mapped_column(String(64), nullable=False, default="backoff")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)


class ReplayAuthorization(ConsumerBase):
    __tablename__ = "replay_authorizations"

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    replay_id: Mapped[UUID] = mapped_column(Uuid, nullable=False, unique=True, default=uuid4)
    operation_id: Mapped[UUID] = mapped_column(Uuid, nullable=False, index=True)
    event_id: Mapped[UUID] = mapped_column(Uuid, nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    authorized_by: Mapped[str] = mapped_column(String(64), nullable=False)
    authorized_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)
    replay_policy: Mapped[str] = mapped_column(String(64), nullable=False, default="controlled")
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="authorized")
    attempt_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    claim_owner: Mapped[str | None] = mapped_column(String(64), nullable=True)
    claim_expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    result: Mapped[str | None] = mapped_column(Text, nullable=True)


class ProbeLease(ConsumerBase):
    """PostgreSQL-coordinated half-open probe admission."""

    __tablename__ = "probe_leases"

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    dependency: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    owner: Mapped[str] = mapped_column(String(64), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)


class AggregateGapBlock(ConsumerBase):
    """Supplemental aggregate-version gap parking (narrow Exp007 scope)."""

    __tablename__ = "aggregate_gap_blocks"

    aggregate_id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    blocked_version: Mapped[int] = mapped_column(Integer, nullable=False)
    expected_version: Mapped[int] = mapped_column(Integer, nullable=False)
    event_id: Mapped[UUID] = mapped_column(Uuid, nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="blocked")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)
