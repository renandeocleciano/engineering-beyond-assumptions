"""Scoped recovery controller: inspect, authorize, controlled/blind replay."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import select
from sqlalchemy.orm import Session

from consumer.db import SessionLocal
from consumer.downstream_client import lookup_operation
from consumer.pipeline import process_payment_succeeded
from consumer.retry_models import ReplayAuthorization, RetryState, RetryWork


def _utcnow() -> datetime:
    return datetime.now(UTC)


@dataclass
class ReplayResult:
    status: str
    replay_id: UUID | None = None
    detail: str | None = None


def list_parked(session: Session) -> list[dict[str, Any]]:
    rows = list(
        session.scalars(
            select(RetryWork).where(
                RetryWork.state.in_(
                    [
                        RetryState.PARKED.value,
                        RetryState.EXHAUSTED.value,
                        RetryState.UNKNOWN.value,
                    ]
                )
            )
        )
    )
    return [
        {
            "operation_id": str(r.operation_id),
            "event_id": str(r.event_id),
            "state": r.state,
            "attempt_count": r.attempt_count,
            "failure_class": r.failure_class,
            "last_error": r.last_error,
        }
        for r in rows
    ]


def authorize_replay(
    session: Session,
    *,
    operation_id: UUID,
    reason: str,
    authorized_by: str,
    policy: str = "controlled",
) -> ReplayAuthorization:
    row = session.scalar(select(RetryWork).where(RetryWork.operation_id == operation_id))
    if row is None:
        raise ValueError("operation_not_found")
    active = session.scalar(
        select(ReplayAuthorization).where(
            ReplayAuthorization.operation_id == operation_id,
            ReplayAuthorization.status.in_(["authorized", "claimed"]),
        )
    )
    if active is not None and policy != "blind":
        raise ValueError("replay_already_active")
    auth = ReplayAuthorization(
        replay_id=uuid4(),
        operation_id=operation_id,
        event_id=row.event_id,
        reason=reason,
        authorized_by=authorized_by,
        replay_policy=policy,
        status="authorized",
    )
    session.add(auth)
    session.flush()
    return auth


def execute_replay(
    *,
    replay_id: UUID,
    owner: str,
    blind: bool = False,
    downstream_healthy: bool = True,
) -> ReplayResult:
    with SessionLocal() as session:
        auth = session.scalar(
            select(ReplayAuthorization).where(ReplayAuthorization.replay_id == replay_id)
        )
        if auth is None:
            return ReplayResult(status="failed", detail="replay_not_found")
        if (
            auth.status == "claimed"
            and auth.claim_owner
            and auth.claim_owner != owner
            and auth.claim_expires_at
            and auth.claim_expires_at > _utcnow()
        ):
            return ReplayResult(status="failed", detail="replay_owned_by_other")

        auth.status = "claimed"
        auth.claim_owner = owner
        auth.claim_expires_at = _utcnow() + timedelta(seconds=5)
        auth.attempt_count += 1

        row = session.scalar(
            select(RetryWork).where(RetryWork.operation_id == auth.operation_id)
        )
        if row is None:
            auth.status = "failed"
            auth.result = "missing_retry_work"
            session.commit()
            return ReplayResult(status="failed", replay_id=replay_id, detail="missing_retry_work")

        if not blind:
            if not downstream_healthy:
                auth.status = "rejected"
                auth.result = "downstream_not_ready"
                session.commit()
                return ReplayResult(
                    status="rejected", replay_id=replay_id, detail="downstream_not_ready"
                )
            lookup = lookup_operation(auth.operation_id)
            if lookup.ok:
                auth.status = "completed"
                auth.result = "already_committed_downstream"
                row.state = RetryState.COMPLETED.value
                session.commit()
                return ReplayResult(
                    status="completed", replay_id=replay_id, detail="reconciled"
                )
            if row.failure_class == "permanent":
                auth.status = "rejected"
                auth.result = "permanent_unresolved"
                session.commit()
                return ReplayResult(
                    status="rejected", replay_id=replay_id, detail="permanent"
                )

        envelope = {
            "event_id": str(row.event_id),
            "event_type": "payment.succeeded",
            "event_version": 1,
            "aggregate_id": str(row.aggregate_id),
            "aggregate_version": row.aggregate_version,
            "occurred_at": row.created_at.isoformat(),
            "payload": {
                "payment_id": str(row.payment_id),
                "merchant_reference": "replay",
                "amount_minor": row.amount_minor,
                "currency": row.currency,
            },
        }
        row.state = RetryState.READY.value
        session.commit()

    with SessionLocal() as session:
        result = process_payment_succeeded(
            session, envelope, owner=owner, traffic_class="replay"
        )

    with SessionLocal() as session:
        auth = session.scalar(
            select(ReplayAuthorization).where(ReplayAuthorization.replay_id == replay_id)
        )
        assert auth is not None
        auth.result = result.outcome
        auth.status = "completed" if result.outcome == "completed" else "reparked"
        session.commit()
    return ReplayResult(status=result.outcome, replay_id=replay_id, detail=result.detail)
