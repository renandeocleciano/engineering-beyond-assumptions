"""Durable retry scheduling with SKIP LOCKED claims."""

from __future__ import annotations

import random
from datetime import UTC, datetime, timedelta
from uuid import UUID

from sqlalchemy import select, text, update
from sqlalchemy.orm import Session

from consumer.retry_models import RetryState, RetryWork
from consumer.settings import ConsumerSettings


def _utcnow() -> datetime:
    return datetime.now(UTC)


def full_jitter_delay_ms(
    attempt_index: int,
    *,
    base_ms: float,
    max_ms: float,
    seed: int,
    operation_id: UUID,
) -> float:
    cap = min(max_ms, base_ms * (2**attempt_index))
    rng = random.Random(f"{seed}:{operation_id}:{attempt_index}")
    return rng.uniform(0.0, cap)


def upsert_schedule(
    session: Session,
    *,
    operation_id: UUID,
    event_id: UUID,
    aggregate_id: UUID,
    aggregate_version: int,
    payment_id: UUID,
    amount_minor: int,
    currency: str,
    failure_class: str,
    error: str,
    strategy: str,
    immediate: bool = False,
    consume_budget: bool = True,
) -> RetryWork:
    """Schedule a durable retry.

    ``consume_budget=False`` is for Circuit Breaker / admission short-circuits:
    work remains recoverable without counting as a downstream HTTP attempt.
    """
    settings = ConsumerSettings()
    now = _utcnow()
    row = session.scalar(select(RetryWork).where(RetryWork.operation_id == operation_id))
    if row is None:
        row = RetryWork(
            operation_id=operation_id,
            event_id=event_id,
            aggregate_id=aggregate_id,
            aggregate_version=aggregate_version,
            payment_id=payment_id,
            amount_minor=amount_minor,
            currency=currency,
            strategy=strategy,
            state=RetryState.SCHEDULED.value,
            attempt_count=0,
            first_failure_at=now,
            deadline_at=now + timedelta(milliseconds=settings.retry_deadline_ms),
        )
        session.add(row)
        session.flush()
    if row.state == RetryState.COMPLETED.value:
        return row

    if consume_budget:
        row.attempt_count += 1
    row.last_failure_at = now
    row.failure_class = failure_class
    row.last_error = error
    row.updated_at = now
    row.claim_owner = None
    row.claim_expires_at = None

    if consume_budget and (
        row.attempt_count >= settings.per_op_retry_budget
        or (row.deadline_at is not None and now >= row.deadline_at)
    ):
        row.state = RetryState.EXHAUSTED.value
        row.next_attempt_at = None
        return row

    if immediate or strategy == "immediate_retry":
        delay = 0.0
    elif not consume_budget:
        # Short deferral while breaker is open — do not explode attempt index.
        delay = min(settings.breaker_open_seconds * 1000.0, settings.retry_max_delay_ms)
    else:
        delay = full_jitter_delay_ms(
            max(0, row.attempt_count - 1),
            base_ms=settings.retry_base_delay_ms,
            max_ms=settings.retry_max_delay_ms,
            seed=settings.retry_jitter_seed,
            operation_id=operation_id,
        )
    row.state = RetryState.SCHEDULED.value
    row.next_attempt_at = now + timedelta(milliseconds=delay)
    return row


def mark_completed(session: Session, operation_id: UUID) -> None:
    row = session.scalar(select(RetryWork).where(RetryWork.operation_id == operation_id))
    if row is None:
        return
    row.state = RetryState.COMPLETED.value
    row.claim_owner = None
    row.claim_expires_at = None
    row.updated_at = _utcnow()


def mark_unknown(session: Session, operation_id: UUID, error: str) -> None:
    row = session.scalar(select(RetryWork).where(RetryWork.operation_id == operation_id))
    if row is None:
        return
    row.state = RetryState.UNKNOWN.value
    row.last_error = error
    row.updated_at = _utcnow()


def mark_parked(session: Session, operation_id: UUID, error: str) -> None:
    row = session.scalar(select(RetryWork).where(RetryWork.operation_id == operation_id))
    if row is None:
        return
    row.state = RetryState.PARKED.value
    row.last_error = error
    row.updated_at = _utcnow()


def claim_due_retries(
    session: Session,
    *,
    owner: str,
    limit: int = 10,
    lease_ms: float = 5_000.0,
) -> list[RetryWork]:
    now = _utcnow()
    expires = now + timedelta(milliseconds=lease_ms)
    result = session.execute(
        text(
            """
            SELECT id FROM retry_work
            WHERE (
                (state IN ('SCHEDULED', 'READY') AND next_attempt_at IS NOT NULL
                 AND next_attempt_at <= :now)
                OR (state = 'CLAIMED' AND claim_expires_at IS NOT NULL
                    AND claim_expires_at < :now)
            )
            ORDER BY next_attempt_at ASC NULLS FIRST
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
        update(RetryWork)
        .where(RetryWork.id.in_(ids))
        .values(
            state=RetryState.CLAIMED.value,
            claim_owner=owner,
            claim_expires_at=expires,
            updated_at=now,
        )
    )
    session.flush()
    return list(session.scalars(select(RetryWork).where(RetryWork.id.in_(ids))))
