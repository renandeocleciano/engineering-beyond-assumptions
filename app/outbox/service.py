"""Atomic outbox enqueue and SKIP LOCKED claim helpers."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from sqlalchemy import select, text, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from app.config import Settings
from app.outbox.events import (
    AGGREGATE_TYPE_PAYMENT,
    PAYMENT_SUCCEEDED,
    build_payment_succeeded_event,
)
from app.outbox.models import OutboxEvent, OutboxPublishAttempt, OutboxStatus
from app.payments.models import PaymentOperation


def _utcnow() -> datetime:
    return datetime.now(UTC)


def enqueue_payment_succeeded(session: Session, payment: PaymentOperation) -> OutboxEvent | None:
    """Insert payment.succeeded intent in the caller's transaction.

    Returns None when a logical event row already exists (idempotent).
    """
    event = build_payment_succeeded_event(
        payment_id=payment.id,
        merchant_reference=payment.merchant_reference,
        amount_minor=payment.amount_minor,
        currency=payment.currency,
        aggregate_version=payment.version,
    )
    stmt = (
        pg_insert(OutboxEvent)
        .values(
            id=event.event_id,
            aggregate_type=AGGREGATE_TYPE_PAYMENT,
            aggregate_id=event.aggregate_id,
            aggregate_version=event.aggregate_version,
            event_type=event.event_type,
            event_version=event.event_version,
            payload=event.to_broker_dict(),
            status=OutboxStatus.PENDING.value,
            created_at=_utcnow(),
            available_at=_utcnow(),
            attempt_count=0,
            correlation_id=event.correlation_id,
            causation_id=event.causation_id,
        )
        .on_conflict_do_nothing(
            constraint="uq_outbox_logical_event",
        )
        .returning(OutboxEvent.id)
    )
    inserted = session.execute(stmt).scalar_one_or_none()
    if inserted is None:
        existing = session.scalar(
            select(OutboxEvent).where(
                OutboxEvent.aggregate_type == AGGREGATE_TYPE_PAYMENT,
                OutboxEvent.aggregate_id == payment.id,
                OutboxEvent.event_type == PAYMENT_SUCCEEDED,
            )
        )
        return existing
    return session.get(OutboxEvent, inserted)


def event_envelope(row: OutboxEvent) -> dict[str, Any]:
    return dict(row.payload)


def claim_outbox_batch(
    session: Session,
    *,
    owner: str,
    batch_size: int | None = None,
    lease_ms: float | None = None,
) -> list[OutboxEvent]:
    """Atomically claim a bounded batch with FOR UPDATE SKIP LOCKED."""
    settings = Settings()
    limit = batch_size if batch_size is not None else settings.outbox_relay_batch_size
    lease = lease_ms if lease_ms is not None else settings.outbox_claim_lease_ms
    now = _utcnow()
    expires = now + timedelta(milliseconds=lease)

    result = session.execute(
        text(
            """
            SELECT id
            FROM outbox_events
            WHERE (
                (status IN ('PENDING', 'RETRY_PENDING') AND available_at <= :now)
                OR (status = 'CLAIMED' AND claim_expires_at IS NOT NULL
                    AND claim_expires_at < :now)
            )
            ORDER BY available_at ASC, created_at ASC
            FOR UPDATE SKIP LOCKED
            LIMIT :limit
            """
        ),
        {"now": now, "limit": limit},
    )
    ids = [row[0] for row in result.fetchall()]
    if not ids:
        return []

    session.execute(
        update(OutboxEvent)
        .where(OutboxEvent.id.in_(ids))
        .values(
            status=OutboxStatus.CLAIMED.value,
            claimed_at=now,
            claim_owner=owner,
            claim_expires_at=expires,
            attempt_count=OutboxEvent.attempt_count + 1,
            last_error=None,
        )
    )
    session.flush()
    rows = list(
        session.scalars(
            select(OutboxEvent)
            .where(OutboxEvent.id.in_(ids))
            .order_by(OutboxEvent.available_at)
        )
    )
    return rows


def mark_published(
    session: Session,
    *,
    event_id: UUID,
    owner: str,
) -> bool:
    """Conditional publish mark — refuses to overwrite a newer owner."""
    result = session.execute(
        update(OutboxEvent)
        .where(
            OutboxEvent.id == event_id,
            OutboxEvent.claim_owner == owner,
            OutboxEvent.status == OutboxStatus.CLAIMED.value,
        )
        .values(
            status=OutboxStatus.PUBLISHED.value,
            published_at=_utcnow(),
            claim_owner=None,
            claim_expires_at=None,
            last_error=None,
        )
    )
    return int(result.rowcount or 0) > 0  # type: ignore[attr-defined]


def mark_retry(
    session: Session,
    *,
    event_id: UUID,
    owner: str,
    error: str,
    backoff_ms: float = 250.0,
) -> bool:
    settings = Settings()
    row = session.get(OutboxEvent, event_id)
    if row is None or row.claim_owner != owner or row.status != OutboxStatus.CLAIMED.value:
        return False
    if row.attempt_count >= settings.outbox_publish_max_attempts:
        row.status = OutboxStatus.FAILED.value
        row.last_error = error
        row.claim_owner = None
        row.claim_expires_at = None
        return True
    row.status = OutboxStatus.RETRY_PENDING.value
    row.last_error = error
    row.available_at = _utcnow() + timedelta(milliseconds=backoff_ms * row.attempt_count)
    row.claim_owner = None
    row.claim_expires_at = None
    return True


def record_publish_attempt(
    session: Session,
    *,
    event_id: UUID,
    attempt_number: int,
    owner: str,
    outcome: str,
    detail: str | None = None,
) -> None:
    session.add(
        OutboxPublishAttempt(
            outbox_event_id=event_id,
            attempt_number=attempt_number,
            relay_owner=owner,
            outcome=outcome,
            detail=detail,
        )
    )


def select_by_aggregate(session: Session, payment_id: UUID) -> OutboxEvent | None:
    return session.scalar(
        select(OutboxEvent).where(
            OutboxEvent.aggregate_type == AGGREGATE_TYPE_PAYMENT,
            OutboxEvent.aggregate_id == payment_id,
            OutboxEvent.event_type == PAYMENT_SUCCEEDED,
        )
    )


def pending_count(session: Session) -> int:
    rows = list(
        session.scalars(
            select(OutboxEvent).where(
                OutboxEvent.status.in_(
                    [
                        OutboxStatus.PENDING.value,
                        OutboxStatus.RETRY_PENDING.value,
                        OutboxStatus.CLAIMED.value,
                    ]
                )
            )
        )
    )
    return len(rows)
