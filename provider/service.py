"""Charge processing and fault injection for the provider simulator."""

from __future__ import annotations

import json
import time
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from provider.models import ProviderCharge
from provider.settings import ProviderSettings


class ProviderConflict(Exception):
    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


class ProviderPreCommitFailure(Exception):
    def __init__(self, message: str = "provider failed before commit") -> None:
        super().__init__(message)
        self.message = message


def _utcnow() -> datetime:
    return datetime.now(UTC)


def create_charge(
    session: Session,
    *,
    merchant_reference: str,
    amount_minor: int,
    currency: str,
    idempotency_key: str | None = None,
    request_fingerprint: str | None = None,
    fault_override: str | None = None,
) -> tuple[ProviderCharge, dict[str, Any]]:
    """Persist a charge according to the configured fault mode.

    Returns (charge_or_replay, transport_hints).
    transport_hints may instruct the HTTP layer to lose/delay the response.
    """
    settings = ProviderSettings()
    if not settings.provider_lab and fault_override:
        raise RuntimeError("fault overrides require PROVIDER_LAB=true")

    mode = fault_override or settings.provider_fault_mode
    if mode == "off":
        mode = "normal"

    enforce = settings.provider_enforce_idempotency or mode == "provider_idempotent"
    if enforce and idempotency_key:
        existing = session.scalar(
            select(ProviderCharge).where(ProviderCharge.idempotency_key == idempotency_key)
        )
        if existing is not None:
            if (
                existing.request_fingerprint
                and request_fingerprint
                and existing.request_fingerprint != request_fingerprint
            ):
                raise ProviderConflict("idempotency key reused with different payload")
            return existing, {"transport": "normal", "replay": True}

    if mode == "fail_before_commit":
        raise ProviderPreCommitFailure()

    if mode == "delay_before_commit":
        time.sleep(max(0.0, settings.provider_fault_delay_ms / 1000.0))

    visible_at = _utcnow()
    if mode in {"delayed_visibility", "lose_response_delayed_visibility"}:
        visible_at = visible_at + timedelta(milliseconds=settings.provider_visibility_delay_ms)

    charge = ProviderCharge(
        merchant_reference=merchant_reference,
        amount_minor=amount_minor,
        currency=currency.upper(),
        status="succeeded",
        visible_at=visible_at,
        fault_mode=mode,
        idempotency_key=idempotency_key,
        request_fingerprint=request_fingerprint,
        metadata_json=json.dumps({"mode": mode}),
    )
    session.add(charge)
    session.commit()
    session.refresh(charge)

    # lose_response*: commit is durable; HTTP layer stalls past client timeouts.
    # delayed_visibility alone returns normally (unit tests / lookup demos).
    transport = "normal"
    if mode in {"lose_response", "lose_response_delayed_visibility"}:
        transport = "lose_response"
    return charge, {"transport": transport, "replay": False}


def get_charge(session: Session, charge_id: UUID) -> ProviderCharge | None:
    return session.get(ProviderCharge, charge_id)


def list_by_reference(
    session: Session,
    merchant_reference: str,
    *,
    include_not_yet_visible: bool = False,
) -> list[ProviderCharge]:
    rows = list(
        session.scalars(
            select(ProviderCharge)
            .where(ProviderCharge.merchant_reference == merchant_reference)
            .order_by(ProviderCharge.created_at.asc())
        )
    )
    if include_not_yet_visible:
        return rows
    now = _utcnow()
    return [row for row in rows if row.visible_at <= now]


def charge_to_dict(charge: ProviderCharge) -> dict[str, Any]:
    return {
        "id": str(charge.id),
        "merchant_reference": charge.merchant_reference,
        "amount_minor": charge.amount_minor,
        "currency": charge.currency,
        "status": charge.status,
        "created_at": charge.created_at.isoformat(),
        "visible_at": charge.visible_at.isoformat(),
        "fault_mode": charge.fault_mode,
        "idempotency_key": charge.idempotency_key,
    }
