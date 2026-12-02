"""Durable reconciliation and post-success external discrepancy audit."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.config import Settings
from app.db import SessionLocal
from app.payments.metrics import ProviderCallMetrics
from app.payments.models import (
    PaymentExternalDiscrepancy,
    PaymentOperation,
)
from app.payments.provider_client import ProviderClient
from app.payments.service import (
    _observe_charge,
    _record_event,
    _transition,
    apply_provider_success,
)
from app.payments.states import IllegalTransition, PaymentStatus


@dataclass
class ReconciliationResult:
    payment_id: UUID
    action: str
    status: str
    observed_charges: int
    duplicate_external_charges: int
    status_lookups: int = 1
    external_discrepancy_status: str = "none"
    metrics: ProviderCallMetrics | None = None


def _utcnow() -> datetime:
    return datetime.now(UTC)


def claim_for_reconciliation(
    session: Session,
    payment_id: UUID,
    *,
    owner: str,
    lease_s: float = 5.0,
) -> PaymentOperation | None:
    payment = session.get(PaymentOperation, payment_id)
    if payment is None:
        return None
    now = _utcnow()
    # Outcome reconciliation is for non-terminal ambiguous states only.
    # SUCCEEDED payments use audit_external_charges instead.
    if payment.status not in {
        PaymentStatus.UNKNOWN.value,
        PaymentStatus.RECONCILING.value,
    }:
        return None
    if (
        payment.status == PaymentStatus.RECONCILING.value
        and payment.claim_expires_at
        and payment.claim_expires_at > now
        and payment.claim_owner != owner
    ):
        return None
    if payment.status == PaymentStatus.UNKNOWN.value:
        try:
            _transition(payment, PaymentStatus.RECONCILING)
        except IllegalTransition:
            return None
    payment.claim_owner = owner
    payment.claim_expires_at = now + timedelta(seconds=lease_s)
    payment.reconciliation_attempts += 1
    payment.updated_at = now
    payment.version += 1
    _record_event(session, payment.id, "reconcile_claimed", owner)
    return payment


def reconcile_payment(
    payment_id: UUID,
    *,
    client: ProviderClient | None = None,
    owner: str | None = None,
    metrics: ProviderCallMetrics | None = None,
) -> ReconciliationResult:
    settings = Settings()
    call_metrics = metrics or ProviderCallMetrics()
    provider = client or ProviderClient(metrics=call_metrics)
    if client is not None and client.metrics is None:
        provider.metrics = call_metrics
    worker = owner or f"recon-{uuid4().hex[:8]}"

    with SessionLocal() as session:
        existing = session.get(PaymentOperation, payment_id)
        if existing is not None and existing.status == PaymentStatus.SUCCEEDED.value:
            # Do not short-circuit discrepancy discovery — route to audit path.
            session.expunge(existing)
            return audit_external_charges(
                payment_id, client=provider, metrics=call_metrics
            )
        payment = claim_for_reconciliation(session, payment_id, owner=worker)
        if payment is None:
            existing = session.get(PaymentOperation, payment_id)
            status = existing.status if existing else "missing"
            disc = (
                existing.external_discrepancy_status
                if existing is not None
                else "none"
            )
            return ReconciliationResult(
                payment_id=payment_id,
                action="skipped",
                status=status,
                observed_charges=0,
                duplicate_external_charges=0,
                status_lookups=0,
                external_discrepancy_status=disc,
                metrics=call_metrics,
            )
        merchant_reference = payment.merchant_reference
        session.commit()

    lookup = provider.lookup_by_reference(
        merchant_reference, purpose="scheduled_reconciliation"
    )

    with SessionLocal() as session:
        payment = session.get(PaymentOperation, payment_id)
        assert payment is not None
        if payment.claim_owner not in {None, worker}:
            if payment.claim_expires_at and payment.claim_expires_at > _utcnow():
                return ReconciliationResult(
                    payment_id=payment_id,
                    action="lost_claim",
                    status=payment.status,
                    observed_charges=0,
                    duplicate_external_charges=0,
                    external_discrepancy_status=payment.external_discrepancy_status,
                    metrics=call_metrics,
                )

        if not lookup.ok:
            if payment.status == PaymentStatus.RECONCILING.value:
                _transition(payment, PaymentStatus.UNKNOWN)
            payment.next_reconciliation_at = _utcnow() + timedelta(
                milliseconds=settings.payment_reconcile_backoff_ms
            )
            payment.last_error = lookup.error or "lookup_failed"
            payment.claim_owner = None
            payment.claim_expires_at = None
            if payment.reconciliation_attempts >= settings.payment_reconcile_max_attempts:
                _transition(payment, PaymentStatus.MANUAL_REVIEW)
                action = "escalated"
            else:
                action = "reschedule"
            _record_event(session, payment.id, "reconcile_lookup_failed", payment.last_error)
            session.commit()
            return ReconciliationResult(
                payment_id=payment_id,
                action=action,
                status=payment.status,
                observed_charges=0,
                duplicate_external_charges=0,
                external_discrepancy_status=payment.external_discrepancy_status,
                metrics=call_metrics,
            )

        for item in lookup.charges:
            _observe_charge(
                session,
                payment,
                charge_id=UUID(str(item["id"])),
                amount_minor=int(item["amount_minor"]),
                currency=str(item["currency"]),
                provider_status=str(item["status"]),
                source="reconciliation",
            )

        observed_count = len(lookup.charges)
        dups = max(0, observed_count - 1)
        if observed_count > 1:
            if payment.status != PaymentStatus.MANUAL_REVIEW.value:
                _transition(payment, PaymentStatus.MANUAL_REVIEW)
            payment.last_error = "multiple_provider_charges"
            payment.claim_owner = None
            payment.claim_expires_at = None
            _open_discrepancy(
                session,
                payment,
                observed_count=observed_count,
                detail="multiple_provider_charges_during_reconcile",
            )
            action = "flag_duplicates"
        elif observed_count == 1:
            apply_provider_success(
                session,
                payment,
                charge_id=UUID(str(lookup.charges[0]["id"])),
                provider_status=str(lookup.charges[0]["status"]),
            )
            action = "resolved_success"
        else:
            if payment.status == PaymentStatus.RECONCILING.value:
                _transition(payment, PaymentStatus.UNKNOWN)
            payment.next_reconciliation_at = _utcnow() + timedelta(
                milliseconds=settings.payment_reconcile_backoff_ms
            )
            payment.claim_owner = None
            payment.claim_expires_at = None
            if payment.reconciliation_attempts >= settings.payment_reconcile_max_attempts:
                _transition(payment, PaymentStatus.MANUAL_REVIEW)
                action = "escalated_not_found"
            else:
                action = "keep_unknown_not_found"
            _record_event(session, payment.id, "reconcile_not_found")

        session.commit()
        session.refresh(payment)
        return ReconciliationResult(
            payment_id=payment_id,
            action=action,
            status=payment.status,
            observed_charges=observed_count,
            duplicate_external_charges=dups,
            external_discrepancy_status=payment.external_discrepancy_status,
            metrics=call_metrics,
        )


def _open_discrepancy(
    session: Session,
    payment: PaymentOperation,
    *,
    observed_count: int,
    detail: str,
) -> PaymentExternalDiscrepancy:
    existing = session.scalar(
        select(PaymentExternalDiscrepancy).where(
            PaymentExternalDiscrepancy.payment_operation_id == payment.id,
            PaymentExternalDiscrepancy.status == "open",
        )
    )
    now = _utcnow()
    if existing is not None:
        existing.observed_charge_count = observed_count
        existing.detail = detail
        existing.updated_at = now
        payment.external_discrepancy_status = "open"
        return existing
    row = PaymentExternalDiscrepancy(
        payment_operation_id=payment.id,
        merchant_reference=payment.merchant_reference,
        observed_charge_count=observed_count,
        status="open",
        detail=detail,
    )
    session.add(row)
    payment.external_discrepancy_status = "open"
    _record_event(session, payment.id, "external_discrepancy_open", detail)
    return row


def audit_external_charges(
    payment_id: UUID,
    *,
    client: ProviderClient | None = None,
    metrics: ProviderCallMetrics | None = None,
) -> ReconciliationResult:
    """Post-success (or any) ordinary status lookup for external discrepancies.

    Keeps SUCCEEDED terminal. Does not use include_hidden.
    Delayed visibility may delay detection until charges become visible.
    """
    call_metrics = metrics or ProviderCallMetrics()
    provider = client or ProviderClient(metrics=call_metrics)
    if client is not None and client.metrics is None:
        provider.metrics = call_metrics

    with SessionLocal() as session:
        payment = session.get(PaymentOperation, payment_id)
        if payment is None:
            return ReconciliationResult(
                payment_id=payment_id,
                action="missing",
                status="missing",
                observed_charges=0,
                duplicate_external_charges=0,
                status_lookups=0,
                metrics=call_metrics,
            )
        merchant_reference = payment.merchant_reference
        prior_status = payment.status

    lookup = provider.lookup_by_reference(
        merchant_reference, purpose="post_success_audit"
    )

    with SessionLocal() as session:
        payment = session.get(PaymentOperation, payment_id)
        assert payment is not None
        if not lookup.ok:
            _record_event(
                session,
                payment.id,
                "post_success_audit_unavailable",
                lookup.error or "lookup_failed",
            )
            session.commit()
            return ReconciliationResult(
                payment_id=payment_id,
                action="audit_provider_unavailable",
                status=payment.status,
                observed_charges=0,
                duplicate_external_charges=0,
                external_discrepancy_status=payment.external_discrepancy_status,
                metrics=call_metrics,
            )

        new_rows = 0
        for item in lookup.charges:
            inserted = _observe_charge(
                session,
                payment,
                charge_id=UUID(str(item["id"])),
                amount_minor=int(item["amount_minor"]),
                currency=str(item["currency"]),
                provider_status=str(item["status"]),
                source="post_success_audit",
            )
            if inserted:
                new_rows += 1

        observed_count = len(lookup.charges)
        dups = max(0, observed_count - 1)
        # SUCCEEDED stays SUCCEEDED.
        if prior_status == PaymentStatus.SUCCEEDED.value:
            assert payment.status == PaymentStatus.SUCCEEDED.value

        if observed_count > 1:
            _open_discrepancy(
                session,
                payment,
                observed_count=observed_count,
                detail="multiple_provider_charges_post_success_audit",
            )
            action = "discrepancy_open"
        elif observed_count == 1:
            action = "audit_ok_single_charge"
        else:
            # NOT_FOUND on ordinary API — may be delayed visibility; do not clear success.
            action = "audit_empty_visible_set"
            _record_event(session, payment.id, "post_success_audit_empty")

        if new_rows == 0 and observed_count > 1 and payment.external_discrepancy_status == "open":
            action = "discrepancy_unchanged"

        session.commit()
        session.refresh(payment)
        return ReconciliationResult(
            payment_id=payment_id,
            action=action,
            status=payment.status,
            observed_charges=observed_count,
            duplicate_external_charges=dups,
            external_discrepancy_status=payment.external_discrepancy_status,
            metrics=call_metrics,
        )


def list_eligible_unknown(session: Session, *, limit: int = 100) -> list[PaymentOperation]:
    now = _utcnow()
    rows = list(
        session.scalars(
            select(PaymentOperation)
            .where(
                PaymentOperation.status.in_(
                    [PaymentStatus.UNKNOWN.value, PaymentStatus.RECONCILING.value]
                ),
                or_(
                    PaymentOperation.next_reconciliation_at.is_(None),
                    PaymentOperation.next_reconciliation_at <= now,
                ),
            )
            .order_by(PaymentOperation.created_at.asc())
            .limit(limit)
        )
    )
    return rows


def run_reconciliation_pass(
    *,
    limit: int = 100,
    client: ProviderClient | None = None,
) -> list[ReconciliationResult]:
    with SessionLocal() as session:
        eligible = list_eligible_unknown(session, limit=limit)
        ids = [row.id for row in eligible]
    return [reconcile_payment(payment_id, client=client) for payment_id in ids]
