from __future__ import annotations

from datetime import UTC, datetime
from uuid import UUID, uuid4

from sqlalchemy import Boolean, DateTime, ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.types import Uuid

from app.db import Base


def _utcnow() -> datetime:
    return datetime.now(UTC)


class PaymentOperation(Base):
    """Durable local payment intention and recovery metadata.

    Accounting boundary: this table is not the Experiment 002 double-entry ledger.
    Local payment outcomes and external provider charges are tracked separately.
    """

    __tablename__ = "payment_operations"
    __table_args__ = (
        UniqueConstraint("scope", "idempotency_key", name="uq_payment_scope_key"),
        UniqueConstraint("merchant_reference", name="uq_payment_merchant_reference"),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    scope: Mapped[str] = mapped_column(String(64), nullable=False, default="lab.payment")
    idempotency_key: Mapped[str] = mapped_column(String(128), nullable=False)
    request_fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    merchant_reference: Mapped[str] = mapped_column(String(128), nullable=False)
    amount_minor: Mapped[int] = mapped_column(Integer, nullable=False)
    currency: Mapped[str] = mapped_column(String(3), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="CREATED")
    provider_charge_id: Mapped[UUID | None] = mapped_column(Uuid, nullable=True)
    provider_status: Mapped[str | None] = mapped_column(String(32), nullable=True)
    attempt_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    last_attempt_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    next_reconciliation_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    reconciliation_attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    recovery_strategy: Mapped[str] = mapped_column(String(64), nullable=False, default="none")
    claim_owner: Mapped[str | None] = mapped_column(String(64), nullable=True)
    claim_expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    # none | open | acknowledged — independent of SUCCEEDED payment outcome.
    external_discrepancy_status: Mapped[str] = mapped_column(
        String(32), nullable=False, default="none"
    )
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class PaymentSubmissionAttempt(Base):
    """Durable record that a provider HTTP submission may have started.

    CLAIMED: local ownership acquired; HTTP not yet authorized.
    DISPATCHED: commit before HTTP — external call may be in flight or completed.
    COMPLETED: local outcome recorded for this attempt.
    ABANDONED: lease expired / ownership lost; must reconcile, not resubmit.
    """

    __tablename__ = "payment_submission_attempts"
    __table_args__ = (
        UniqueConstraint(
            "payment_operation_id",
            "attempt_number",
            name="uq_payment_submission_attempt_number",
        ),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    payment_operation_id: Mapped[UUID] = mapped_column(
        Uuid, ForeignKey("payment_operations.id"), nullable=False, index=True
    )
    attempt_number: Mapped[int] = mapped_column(Integer, nullable=False)
    claim_owner: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="CLAIMED")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)
    dispatched_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    provider_charge_id: Mapped[UUID | None] = mapped_column(Uuid, nullable=True)
    lab_explicit_resubmit: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)


class PaymentObservedCharge(Base):
    """Provider charges observed for a local payment (may be more than one)."""

    __tablename__ = "payment_observed_charges"
    __table_args__ = (
        UniqueConstraint(
            "payment_operation_id",
            "provider_charge_id",
            name="uq_payment_observed_charge",
        ),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    payment_operation_id: Mapped[UUID] = mapped_column(
        Uuid, ForeignKey("payment_operations.id"), nullable=False, index=True
    )
    provider_charge_id: Mapped[UUID] = mapped_column(Uuid, nullable=False)
    merchant_reference: Mapped[str] = mapped_column(String(128), nullable=False)
    amount_minor: Mapped[int] = mapped_column(Integer, nullable=False)
    currency: Mapped[str] = mapped_column(String(3), nullable=False)
    provider_status: Mapped[str] = mapped_column(String(32), nullable=False)
    observed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)
    source: Mapped[str] = mapped_column(String(32), nullable=False, default="lookup")


class PaymentExternalDiscrepancy(Base):
    """Open external financial discrepancy for a (possibly SUCCEEDED) payment."""

    __tablename__ = "payment_external_discrepancies"

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    payment_operation_id: Mapped[UUID] = mapped_column(
        Uuid, ForeignKey("payment_operations.id"), nullable=False, index=True
    )
    merchant_reference: Mapped[str] = mapped_column(String(128), nullable=False)
    observed_charge_count: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="open")
    detail: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)


class PaymentEvent(Base):
    """Structured timeline for a payment operation."""

    __tablename__ = "payment_events"

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    payment_operation_id: Mapped[UUID] = mapped_column(
        Uuid, ForeignKey("payment_operations.id"), nullable=False, index=True
    )
    event_type: Mapped[str] = mapped_column(String(64), nullable=False)
    detail: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)
