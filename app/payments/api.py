"""HTTP contracts for Experiment 005 payments."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Depends, Header, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.config import Settings
from app.db import SessionLocal, get_session
from app.payments.reconciliation import (
    audit_external_charges,
    reconcile_payment,
    run_reconciliation_pass,
)
from app.payments.service import (
    PaymentConflict,
    PaymentNotFound,
    execute_payment,
    get_payment,
    payment_audit,
)

router = APIRouter()
SessionDep = Annotated[Session, Depends(get_session)]
_CURRENCY = Field(pattern=r"^[A-Z]{3}$")


class PaymentCreate(BaseModel):
    amount_minor: int = Field(gt=0)
    currency: str = _CURRENCY
    recovery_strategy: str = Field(
        default="conservative",
        description=(
            "none | blind_retry | lookup_then_retry | conservative | provider_idempotent"
        ),
    )
    # Laboratory-only provider fault override forwarded when EXPERIMENT_005_LAB is on.
    fault_mode: str | None = None


class PaymentResponse(BaseModel):
    id: UUID
    idempotency_key: str
    merchant_reference: str
    amount_minor: int
    currency: str
    status: str
    provider_charge_id: UUID | None
    attempt_count: int
    recovery_strategy: str
    external_discrepancy_status: str = "none"
    created_at: datetime
    updated_at: datetime
    resolved_at: datetime | None
    replay: bool = False


def _to_response(payment: Any, *, replay: bool = False) -> PaymentResponse:
    return PaymentResponse(
        id=payment.id,
        idempotency_key=payment.idempotency_key,
        merchant_reference=payment.merchant_reference,
        amount_minor=payment.amount_minor,
        currency=payment.currency,
        status=payment.status,
        provider_charge_id=payment.provider_charge_id,
        attempt_count=payment.attempt_count,
        recovery_strategy=payment.recovery_strategy,
        external_discrepancy_status=getattr(
            payment, "external_discrepancy_status", "none"
        ),
        created_at=payment.created_at,
        updated_at=payment.updated_at,
        resolved_at=payment.resolved_at,
        replay=replay,
    )


@router.post("/payments", response_model=PaymentResponse, status_code=201)
def post_payment(
    payload: PaymentCreate,
    idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
) -> PaymentResponse:
    if idempotency_key is None:
        raise HTTPException(status_code=400, detail="Idempotency-Key header is required")
    settings = Settings()
    fault = payload.fault_mode if settings.experiment_005_lab else None
    try:
        outcome = execute_payment(
            idempotency_key=idempotency_key,
            amount_minor=payload.amount_minor,
            currency=payload.currency,
            recovery_strategy=payload.recovery_strategy,
            fault_mode=fault,
        )
    except PaymentConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return _to_response(outcome.payment, replay=outcome.replay)


@router.get("/payments/{payment_id}", response_model=PaymentResponse)
def read_payment(payment_id: UUID, session: SessionDep) -> PaymentResponse:
    try:
        payment = get_payment(session, payment_id)
    except PaymentNotFound as exc:
        raise HTTPException(status_code=404, detail="payment not found") from exc
    return _to_response(payment)


@router.get("/payments/{payment_id}/audit")
def read_payment_audit(payment_id: UUID, session: SessionDep) -> dict[str, Any]:
    try:
        return payment_audit(session, payment_id)
    except PaymentNotFound as exc:
        raise HTTPException(status_code=404, detail="payment not found") from exc


@router.post("/payments/{payment_id}/reconcile")
def post_reconcile(payment_id: UUID) -> dict[str, Any]:
    result = reconcile_payment(payment_id)
    return {
        "payment_id": str(result.payment_id),
        "action": result.action,
        "status": result.status,
        "observed_charges": result.observed_charges,
        "duplicate_external_charges": result.duplicate_external_charges,
        "status_lookups": result.status_lookups,
        "external_discrepancy_status": result.external_discrepancy_status,
    }


@router.post("/payments/{payment_id}/audit-external")
def post_audit_external(payment_id: UUID) -> dict[str, Any]:
    """Ordinary provider status audit; keeps SUCCEEDED terminal if already set."""
    result = audit_external_charges(payment_id)
    return {
        "payment_id": str(result.payment_id),
        "action": result.action,
        "status": result.status,
        "observed_charges": result.observed_charges,
        "duplicate_external_charges": result.duplicate_external_charges,
        "external_discrepancy_status": result.external_discrepancy_status,
        "metrics": result.metrics.snapshot() if result.metrics else None,
    }


@router.post("/lab/experiment-005/reconcile")
def lab_reconcile_pass(limit: Annotated[int, Query(ge=1, le=500)] = 100) -> dict[str, Any]:
    settings = Settings()
    if not settings.experiment_005_lab:
        raise HTTPException(status_code=404, detail="Experiment 005 lab mode disabled")
    results = run_reconciliation_pass(limit=limit)
    return {
        "count": len(results),
        "results": [
            {
                "payment_id": str(item.payment_id),
                "action": item.action,
                "status": item.status,
                "observed_charges": item.observed_charges,
                "duplicate_external_charges": item.duplicate_external_charges,
            }
            for item in results
        ],
    }


@router.get("/lab/experiment-005/metrics")
def lab_metrics() -> dict[str, Any]:
    settings = Settings()
    if not settings.experiment_005_lab:
        raise HTTPException(status_code=404, detail="Experiment 005 lab mode disabled")
    from sqlalchemy import func, select

    from app.payments.models import PaymentObservedCharge, PaymentOperation

    with SessionLocal() as session:
        by_status = dict(
            session.execute(
                select(PaymentOperation.status, func.count()).group_by(PaymentOperation.status)
            ).all()
        )
        payments = int(session.scalar(select(func.count()).select_from(PaymentOperation)) or 0)
        observed = int(
            session.scalar(select(func.count()).select_from(PaymentObservedCharge)) or 0
        )
    return {
        "payments": payments,
        "observed_charges": observed,
        "by_status": by_status,
        "provider_base_url": settings.provider_base_url,
    }
