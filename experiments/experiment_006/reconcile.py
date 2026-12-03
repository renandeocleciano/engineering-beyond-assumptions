"""End-to-end reconciliation across payment → outbox → broker → consumer."""

from __future__ import annotations

from typing import Any
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.outbox.events import PAYMENT_SUCCEEDED
from app.outbox.models import OutboxEvent, OutboxPublishAttempt, OutboxStatus
from app.payments.models import PaymentOperation
from app.payments.states import PaymentStatus
from consumer.db import SessionLocal as ConsumerSessionLocal
from consumer.models import CurrencyTotal, FinancialProjection, ProcessedEvent
from experiments.experiment_006.topology import DLQ_NAME, queue_message_count_sync


def reconcile_run(
    session: Session,
    *,
    rabbitmq_url: str,
    payment_ids: list[UUID] | None = None,
) -> dict[str, Any]:
    pay_q = select(PaymentOperation).where(
        PaymentOperation.status == PaymentStatus.SUCCEEDED.value
    )
    if payment_ids:
        pay_q = pay_q.where(PaymentOperation.id.in_(payment_ids))
    payments = list(session.scalars(pay_q))

    outbox_rows = list(
        session.scalars(
            select(OutboxEvent).where(OutboxEvent.event_type == PAYMENT_SUCCEEDED)
        )
    )
    if payment_ids:
        wanted = set(payment_ids)
        outbox_rows = [row for row in outbox_rows if row.aggregate_id in wanted]

    publish_attempts = session.scalar(select(func.count()).select_from(OutboxPublishAttempt)) or 0
    confirms = session.scalar(
        select(func.count()).select_from(OutboxPublishAttempt).where(
            OutboxPublishAttempt.outcome == "confirmed"
        )
    ) or 0

    with ConsumerSessionLocal() as consumer_session:
        projections = list(consumer_session.scalars(select(FinancialProjection)))
        processed = list(consumer_session.scalars(select(ProcessedEvent)))
        totals = {
            row.currency: row.total_amount_minor
            for row in consumer_session.scalars(select(CurrencyTotal))
        }

    if payment_ids:
        wanted = set(payment_ids)
        projections = [row for row in projections if row.payment_id in wanted]
        processed = [row for row in processed if row.aggregate_id in wanted]

    payment_ids_succeeded = {p.id for p in payments}
    outbox_by_aggregate = {row.aggregate_id: row for row in outbox_rows}
    projection_by_payment = {row.payment_id: row for row in projections}

    missing_outbox = sorted(
        str(pid) for pid in payment_ids_succeeded if pid not in outbox_by_aggregate
    )
    missing_projection = sorted(
        str(pid) for pid in payment_ids_succeeded if pid not in projection_by_payment
    )
    duplicate_projections = max(0, len(projections) - len(projection_by_payment))

    unresolved = [
        str(row.id)
        for row in outbox_rows
        if row.status != OutboxStatus.PUBLISHED.value
        and row.aggregate_id in payment_ids_succeeded
    ]

    dlq_count: int | None
    dlq_error: str | None
    try:
        dlq_count = queue_message_count_sync(rabbitmq_url, DLQ_NAME)
        dlq_error = None
    except Exception as exc:  # noqa: BLE001
        dlq_count = None
        dlq_error = str(exc)

    violations = 0
    if missing_outbox:
        # Only a violation under outbox mode; caller interprets strategy.
        violations += len(missing_outbox)
    if duplicate_projections:
        violations += duplicate_projections

    return {
        "succeeded_payments": len(payments),
        "outbox_events": len(outbox_rows),
        "outbox_published": sum(
            1 for row in outbox_rows if row.status == OutboxStatus.PUBLISHED.value
        ),
        "publish_attempts": int(publish_attempts),
        "publisher_confirms": int(confirms),
        "processed_events": len(processed),
        "projections": len(projections),
        "unique_projection_payments": len(projection_by_payment),
        "duplicate_business_effects": duplicate_projections,
        "currency_totals": totals,
        "missing_outbox_for_succeeded": missing_outbox,
        "missing_projection_for_succeeded": missing_projection,
        "unresolved_outbox_event_ids": unresolved,
        "dlq_messages": dlq_count,
        "dlq_error": dlq_error,
        "financial_invariant_violations": violations,
        "accounting_boundary": (
            "consumer FinancialProjection is a reporting projection, "
            "not Experiment 002 double-entry ledger settlement"
        ),
    }
