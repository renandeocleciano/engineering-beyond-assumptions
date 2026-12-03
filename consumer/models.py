"""Consumer-owned projection store (not Experiment 002 ledger)."""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import UUID, uuid4

from sqlalchemy import Boolean, DateTime, Integer, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.types import Uuid

from consumer.db import ConsumerBase


def _utcnow() -> datetime:
    return datetime.now(UTC)


class ProcessedEvent(ConsumerBase):
    __tablename__ = "processed_events"

    event_id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    event_type: Mapped[str] = mapped_column(String(64), nullable=False)
    aggregate_id: Mapped[UUID] = mapped_column(Uuid, nullable=False, index=True)
    aggregate_version: Mapped[int] = mapped_column(Integer, nullable=False)
    processed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)
    consumer_owner: Mapped[str] = mapped_column(String(64), nullable=False)


class FinancialProjection(ConsumerBase):
    """One row per successfully processed payment.succeeded event."""

    __tablename__ = "financial_projections"
    __table_args__ = (
        UniqueConstraint("payment_id", name="uq_financial_projection_payment"),
        UniqueConstraint("source_event_id", name="uq_financial_projection_event"),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    payment_id: Mapped[UUID] = mapped_column(Uuid, nullable=False)
    amount_minor: Mapped[int] = mapped_column(Integer, nullable=False)
    currency: Mapped[str] = mapped_column(String(3), nullable=False)
    processed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)
    source_event_id: Mapped[UUID] = mapped_column(Uuid, nullable=False)
    accounting_boundary: Mapped[str] = mapped_column(
        String(128),
        nullable=False,
        default="reporting_projection_not_ledger",
    )


class CurrencyTotal(ConsumerBase):
    """Running total used to expose unsafe duplicate effects."""

    __tablename__ = "currency_totals"

    currency: Mapped[str] = mapped_column(String(3), primary_key=True)
    total_amount_minor: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    update_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)


class ConsumerDeliveryMetric(ConsumerBase):
    """Lightweight delivery counters for laboratory reconciliation."""

    __tablename__ = "consumer_delivery_metrics"

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    event_id: Mapped[UUID | None] = mapped_column(Uuid, nullable=True, index=True)
    delivery_tag: Mapped[str] = mapped_column(String(64), nullable=False)
    redelivered: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    outcome: Mapped[str] = mapped_column(String(32), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)
