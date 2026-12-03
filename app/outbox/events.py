"""Typed payment.succeeded event envelope."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any
from uuid import NAMESPACE_URL, UUID, uuid4, uuid5

from pydantic import BaseModel, Field, ValidationError

PAYMENT_SUCCEEDED = "payment.succeeded"
SUPPORTED_EVENT_VERSION = 1
AGGREGATE_TYPE_PAYMENT = "payment_operation"


def stable_payment_succeeded_event_id(payment_id: UUID) -> UUID:
    """One logical success event identity per payment aggregate."""
    return uuid5(NAMESPACE_URL, f"eba.payment.succeeded:{payment_id}")


class PaymentSucceededPayload(BaseModel):
    payment_id: UUID
    merchant_reference: str
    amount_minor: int = Field(ge=0)
    currency: str = Field(min_length=3, max_length=3)


class PaymentSucceededEvent(BaseModel):
    event_id: UUID
    event_type: str = PAYMENT_SUCCEEDED
    event_version: int = SUPPORTED_EVENT_VERSION
    aggregate_id: UUID
    aggregate_version: int
    occurred_at: datetime
    correlation_id: UUID | None = None
    causation_id: UUID | None = None
    payload: PaymentSucceededPayload

    def to_broker_dict(self) -> dict[str, Any]:
        return self.model_dump(mode="json")


def build_payment_succeeded_event(
    *,
    payment_id: UUID,
    merchant_reference: str,
    amount_minor: int,
    currency: str,
    aggregate_version: int,
    correlation_id: UUID | None = None,
    causation_id: UUID | None = None,
    occurred_at: datetime | None = None,
) -> PaymentSucceededEvent:
    return PaymentSucceededEvent(
        event_id=stable_payment_succeeded_event_id(payment_id),
        aggregate_id=payment_id,
        aggregate_version=aggregate_version,
        occurred_at=occurred_at or datetime.now(UTC),
        correlation_id=correlation_id or uuid4(),
        causation_id=causation_id,
        payload=PaymentSucceededPayload(
            payment_id=payment_id,
            merchant_reference=merchant_reference,
            amount_minor=amount_minor,
            currency=currency.upper(),
        ),
    )


def parse_payment_succeeded_event(raw: dict[str, Any]) -> PaymentSucceededEvent:
    event = PaymentSucceededEvent.model_validate(raw)
    if event.event_type != PAYMENT_SUCCEEDED:
        raise ValueError(f"unsupported event_type: {event.event_type}")
    if event.event_version != SUPPORTED_EVENT_VERSION:
        raise ValueError(f"unsupported event_version: {event.event_version}")
    return event


def validation_failure_kind(raw: Any) -> str:
    """Classify poison / invalid messages for DLQ routing."""
    if not isinstance(raw, dict):
        return "invalid_schema"
    event_type = raw.get("event_type")
    if event_type is not None and event_type != PAYMENT_SUCCEEDED:
        return "unknown_event_type"
    version = raw.get("event_version")
    if version is not None and version != SUPPORTED_EVENT_VERSION:
        return "unsupported_version"
    try:
        parse_payment_succeeded_event(raw)
    except (ValidationError, ValueError, TypeError):
        return "invalid_schema"
    return "ok"
