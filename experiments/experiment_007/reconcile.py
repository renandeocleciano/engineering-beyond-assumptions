"""Independent source→downstream reconciliation for Experiment 007."""

from __future__ import annotations

from typing import Any
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from consumer.db import SessionLocal as ConsumerSession
from consumer.models import FinancialProjection, ProcessedEvent
from consumer.retry_models import RetryState, RetryWork
from downstream.db import SessionLocal as DownstreamSession
from downstream.models import DownstreamHttpAttempt, DownstreamOperation


def classify_operation(session: Session, operation_id: UUID) -> str:
    with ConsumerSession() as csession:
        work = csession.scalar(select(RetryWork).where(RetryWork.operation_id == operation_id))
        processed = csession.get(ProcessedEvent, operation_id)
    with DownstreamSession() as dsession:
        effect = dsession.scalar(
            select(DownstreamOperation).where(DownstreamOperation.operation_id == operation_id)
        )
    if effect is not None and processed is not None:
        return "COMPLETED"
    if effect is not None and processed is None:
        return "INCONSISTENT"
    if work is None:
        return "UNRESOLVED"
    if work.state == RetryState.COMPLETED.value:
        return "COMPLETED" if effect is not None else "INCONSISTENT"
    if work.state == RetryState.UNKNOWN.value:
        return "UNKNOWN"
    if work.state == RetryState.PARKED.value:
        return "PARKED"
    if work.state == RetryState.EXHAUSTED.value:
        return "EXHAUSTED"
    if work.state in {RetryState.SCHEDULED.value, RetryState.READY.value, RetryState.CLAIMED.value}:
        return "RETRY_SCHEDULED"
    return "UNRESOLVED"


def reconcile_run(*, operation_ids: list[UUID]) -> dict[str, Any]:
    classes: dict[str, int] = {}
    details = []
    for oid in operation_ids:
        with ConsumerSession() as session:
            label = classify_operation(session, oid)
        classes[label] = classes.get(label, 0) + 1
        details.append({"operation_id": str(oid), "class": label})

    with DownstreamSession() as dsession:
        http_attempts = (
            dsession.scalar(select(func.count()).select_from(DownstreamHttpAttempt)) or 0
        )
        effects = dsession.scalar(select(func.count()).select_from(DownstreamOperation)) or 0
    with ConsumerSession() as csession:
        projections = csession.scalar(select(func.count()).select_from(FinancialProjection)) or 0
        processed = csession.scalar(select(func.count()).select_from(ProcessedEvent)) or 0

    return {
        "operation_count": len(operation_ids),
        "classes": classes,
        "details": details,
        "downstream_http_attempts": int(http_attempts),
        "downstream_effects": int(effects),
        "projections": int(projections),
        "processed_events": int(processed),
        "duplicate_business_effects": max(0, int(effects) - len(set(operation_ids))),
    }
