"""Laboratory-only unsafe dual-write: commit payment, then publish.

This path intentionally has no outbox. A crash after commit loses the event.
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

from app.config import Settings
from app.outbox.events import build_payment_succeeded_event
from app.outbox.faults import maybe_lab_crash, raise_lab_exception
from app.outbox.publisher import PublishResult, publish_sync
from app.payments.models import PaymentOperation


def require_direct_lab() -> None:
    settings = Settings()
    if not settings.experiment_006_lab:
        raise RuntimeError("direct publication is laboratory-only (experiment_006_lab)")
    if settings.payment_publication_mode != "direct":
        raise RuntimeError("payment_publication_mode must be 'direct'")


def publish_payment_succeeded_direct(
    payment: PaymentOperation,
    *,
    hard_exit: bool = True,
) -> PublishResult:
    require_direct_lab()
    event = build_payment_succeeded_event(
        payment_id=payment.id,
        merchant_reference=payment.merchant_reference,
        amount_minor=payment.amount_minor,
        currency=payment.currency,
        aggregate_version=payment.version,
    )
    event_id = str(event.event_id)
    if hard_exit:
        maybe_lab_crash(
            "AFTER_PAYMENT_COMMIT_BEFORE_DIRECT_PUBLISH",
            event_id=event_id,
            detail={"payment_id": str(payment.id)},
        )
    else:
        raise_lab_exception(
            "AFTER_PAYMENT_COMMIT_BEFORE_DIRECT_PUBLISH",
            event_id=event_id,
        )
    return publish_sync(event.to_broker_dict(), event_id=event.event_id)


def payment_snapshot_dict(payment: PaymentOperation) -> dict[str, Any]:
    return {
        "id": str(payment.id),
        "merchant_reference": payment.merchant_reference,
        "amount_minor": payment.amount_minor,
        "currency": payment.currency,
        "version": payment.version,
        "status": payment.status,
    }


def publish_from_snapshot(
    snapshot: dict[str, Any],
    *,
    hard_exit: bool = True,
) -> PublishResult:
    """Publish using a detached payment snapshot (after session closed)."""
    class _Snap:
        id = UUID(str(snapshot["id"]))
        merchant_reference = str(snapshot["merchant_reference"])
        amount_minor = int(snapshot["amount_minor"])
        currency = str(snapshot["currency"])
        version = int(snapshot["version"])

    return publish_payment_succeeded_direct(_Snap(), hard_exit=hard_exit)  # type: ignore[arg-type]
