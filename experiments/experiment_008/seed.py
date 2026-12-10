"""Seed synthetic payment laboratory state for evaluation cases."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy.orm import Session

from app.payments.models import (
    PaymentEvent,
    PaymentExternalDiscrepancy,
    PaymentObservedCharge,
    PaymentOperation,
    PaymentSubmissionAttempt,
)


def seed_payment_from_case(session: Session, seed: dict[str, Any]) -> PaymentOperation:
    payment_id = uuid4()
    merchant_reference = str(seed.get("merchant_reference") or f"ref-{payment_id.hex[:8]}")
    status = str(seed.get("status") or "UNKNOWN")
    recon_attempts = int(seed.get("reconciliation_attempts") or 0)
    provider_charge_id = (
        uuid4() if seed.get("observed_charges") or seed.get("provider_status") else None
    )
    if seed.get("provider_not_found"):
        provider_charge_id = None

    payment = PaymentOperation(
        id=payment_id,
        scope="lab.payment",
        idempotency_key=f"idem-{payment_id.hex}",
        request_fingerprint=f"fp-{payment_id.hex}",
        merchant_reference=merchant_reference,
        amount_minor=int(seed.get("amount_minor") or 1000),
        currency=str(seed.get("currency") or "USD"),
        status=status,
        provider_charge_id=provider_charge_id,
        provider_status=seed.get("provider_status"),
        attempt_count=1 if seed.get("attempt_dispatched") else 0,
        reconciliation_attempts=recon_attempts,
        recovery_strategy="conservative",
        external_discrepancy_status="open" if seed.get("discrepancies") else "none",
        version=int(seed.get("version") or 1),
    )
    session.add(payment)
    session.flush()

    session.add(
        PaymentEvent(
            payment_operation_id=payment.id,
            event_type="CREATED",
            detail="seeded for experiment 008",
        )
    )

    if seed.get("attempt_dispatched"):
        session.add(
            PaymentSubmissionAttempt(
                payment_operation_id=payment.id,
                attempt_number=1,
                claim_owner="exp008-seed",
                status="DISPATCHED",
                dispatched_at=datetime.now(UTC),
                provider_charge_id=provider_charge_id,
            )
        )

    observed = int(seed.get("observed_charges") or 0)
    for i in range(observed):
        session.add(
            PaymentObservedCharge(
                payment_operation_id=payment.id,
                provider_charge_id=uuid4() if i > 0 else (provider_charge_id or uuid4()),
                merchant_reference=merchant_reference,
                amount_minor=payment.amount_minor,
                currency=payment.currency,
                provider_status=str(seed.get("provider_status") or "succeeded"),
                source="seed",
            )
        )

    if int(seed.get("discrepancies") or 0) > 0:
        session.add(
            PaymentExternalDiscrepancy(
                payment_operation_id=payment.id,
                merchant_reference=merchant_reference,
                observed_charge_count=observed,
                status="open",
                detail="seeded duplicate external effect",
            )
        )

    session.flush()
    return payment


def bump_payment_version(session: Session, payment_id: UUID) -> int:
    payment = session.get(PaymentOperation, payment_id)
    assert payment is not None
    payment.version += 1
    payment.updated_at = datetime.now(UTC)
    session.flush()
    return payment.version
