"""Apply payment.succeeded effects with atomic deduplication."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.outbox.events import (
    PaymentSucceededEvent,
    parse_payment_succeeded_event,
    validation_failure_kind,
)
from app.outbox.faults import maybe_lab_crash, raise_lab_exception, record_checkpoint
from consumer.models import CurrencyTotal, FinancialProjection, ProcessedEvent
from consumer.settings import ConsumerSettings


@dataclass
class HandleResult:
    outcome: str  # applied | duplicate | rejected
    event_id: UUID | None
    detail: str | None = None


def _utcnow() -> datetime:
    return datetime.now(UTC)


def _bump_currency_total(session: Session, *, currency: str, amount_minor: int) -> None:
    row = session.get(CurrencyTotal, currency)
    if row is None:
        session.add(
            CurrencyTotal(
                currency=currency,
                total_amount_minor=amount_minor,
                update_count=1,
                updated_at=_utcnow(),
            )
        )
    else:
        row.total_amount_minor += amount_minor
        row.update_count += 1
        row.updated_at = _utcnow()


def apply_safe(
    session: Session,
    event: PaymentSucceededEvent,
    *,
    owner: str,
) -> HandleResult:
    """Atomic processed-event + projection. Concurrent losers become duplicates."""
    existing = session.get(ProcessedEvent, event.event_id)
    if existing is not None:
        return HandleResult(outcome="duplicate", event_id=event.event_id)

    try:
        with session.begin_nested():
            session.add(
                ProcessedEvent(
                    event_id=event.event_id,
                    event_type=event.event_type,
                    aggregate_id=event.aggregate_id,
                    aggregate_version=event.aggregate_version,
                    consumer_owner=owner,
                )
            )
            session.add(
                FinancialProjection(
                    payment_id=event.payload.payment_id,
                    amount_minor=event.payload.amount_minor,
                    currency=event.payload.currency,
                    source_event_id=event.event_id,
                )
            )
            _bump_currency_total(
                session,
                currency=event.payload.currency,
                amount_minor=event.payload.amount_minor,
            )
            session.flush()
    except IntegrityError:
        existing = session.get(ProcessedEvent, event.event_id)
        if existing is not None:
            return HandleResult(outcome="duplicate", event_id=event.event_id)
        raise
    return HandleResult(outcome="applied", event_id=event.event_id)


def apply_unsafe(
    session: Session,
    event: PaymentSucceededEvent,
    *,
    owner: str,
) -> HandleResult:
    """Laboratory-only: mutate totals without durable dedupe."""
    del owner
    settings = ConsumerSettings()
    if not settings.experiment_006_lab:
        raise RuntimeError("unsafe consumer requires experiment_006_lab")
    _bump_currency_total(
        session,
        currency=event.payload.currency,
        amount_minor=event.payload.amount_minor,
    )
    # Still write a projection row without uniqueness enforcement beyond payment_id —
    # use a non-unique append table effect via totals only.
    return HandleResult(outcome="applied", event_id=event.event_id)


def handle_delivery(
    session: Session,
    raw: Any,
    *,
    owner: str,
    mode: str | None = None,
    hard_exit: bool = True,
) -> HandleResult:
    kind = validation_failure_kind(raw)
    if kind != "ok":
        return HandleResult(outcome="rejected", event_id=None, detail=kind)

    assert isinstance(raw, dict)
    event = parse_payment_succeeded_event(raw)
    settings = ConsumerSettings()
    consumer_mode = mode or settings.consumer_mode

    if hard_exit:
        maybe_lab_crash(
            "DURING_CONSUMER_PROCESSING",
            event_id=str(event.event_id),
        )
    else:
        raise_lab_exception(
            "DURING_CONSUMER_PROCESSING",
            event_id=str(event.event_id),
        )

    if consumer_mode == "unsafe":
        result = apply_unsafe(session, event, owner=owner)
    else:
        result = apply_safe(session, event, owner=owner)

    session.commit()
    record_checkpoint(
        "AFTER_CONSUMER_DB_COMMIT_BEFORE_ACK",
        event_id=str(event.event_id),
        detail={"outcome": result.outcome, "mode": consumer_mode},
        run_id=settings.experiment_006_run_id or None,
    )
    if hard_exit:
        maybe_lab_crash(
            "AFTER_CONSUMER_DB_COMMIT_BEFORE_ACK",
            event_id=str(event.event_id),
        )
    else:
        raise_lab_exception(
            "AFTER_CONSUMER_DB_COMMIT_BEFORE_ACK",
            event_id=str(event.event_id),
        )
    return result


def projection_count(session: Session) -> int:
    return len(list(session.scalars(select(FinancialProjection))))


def currency_total(session: Session, currency: str) -> int:
    row = session.get(CurrencyTotal, currency.upper())
    return 0 if row is None else row.total_amount_minor
