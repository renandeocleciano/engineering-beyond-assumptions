"""Persist financial operations with stable operation identity."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from downstream.models import DownstreamHttpAttempt, DownstreamOperation


def fingerprint(amount_minor: int, currency: str, payment_id: UUID, event_id: UUID) -> str:
    raw = f"{payment_id}|{event_id}|{amount_minor}|{currency.upper()}"
    return hashlib.sha256(raw.encode()).hexdigest()


@dataclass
class OperationResult:
    status: str  # created | replay | conflict
    operation: DownstreamOperation | None
    detail: str | None = None


def create_or_get_operation(
    session: Session,
    *,
    operation_id: UUID,
    payment_id: UUID,
    source_event_id: UUID,
    amount_minor: int,
    currency: str,
) -> OperationResult:
    currency = currency.upper()
    fp = fingerprint(amount_minor, currency, payment_id, source_event_id)
    existing = session.scalar(
        select(DownstreamOperation).where(DownstreamOperation.operation_id == operation_id)
    )
    if existing is not None:
        if existing.request_fingerprint != fp:
            return OperationResult(
                status="conflict", operation=existing, detail="fingerprint_mismatch"
            )
        return OperationResult(status="replay", operation=existing)
    try:
        with session.begin_nested():
            row = DownstreamOperation(
                operation_id=operation_id,
                payment_id=payment_id,
                source_event_id=source_event_id,
                amount_minor=amount_minor,
                currency=currency,
                request_fingerprint=fp,
                status="committed",
            )
            session.add(row)
            session.flush()
    except IntegrityError:
        existing = session.scalar(
            select(DownstreamOperation).where(DownstreamOperation.operation_id == operation_id)
        )
        if existing is None:
            raise
        if existing.request_fingerprint != fp:
            return OperationResult(
                status="conflict", operation=existing, detail="fingerprint_mismatch"
            )
        return OperationResult(status="replay", operation=existing)
    return OperationResult(status="created", operation=row)


def record_attempt(
    session: Session,
    *,
    operation_id: UUID | None,
    outcome: str,
    status_code: int | None,
    detail: str | None,
    phase: str,
    latency_ms: float | None,
) -> None:
    session.add(
        DownstreamHttpAttempt(
            operation_id=operation_id,
            outcome=outcome,
            status_code=status_code,
            detail=detail,
            phase=phase,
            latency_ms=latency_ms,
        )
    )
