"""Local payment workflow with durable state around external HTTP calls.

Transaction boundaries (never hold a local TX across the provider HTTP call):

1. Persist CREATED intent + commit
2. Claim SUBMITTING + durable attempt + commit
3. Mark attempt DISPATCHED + commit
4. Call provider over HTTP (no open local transaction)
5. Persist the observed outcome + commit

Lease expiry abandons to UNKNOWN + reconciliation — never resubmits.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.config import Settings
from app.db import SessionLocal
from app.outbox.direct import publish_from_snapshot
from app.outbox.events import stable_payment_succeeded_event_id
from app.outbox.faults import maybe_lab_crash
from app.outbox.service import enqueue_payment_succeeded
from app.payments.fingerprint import (
    PAYMENT_SCOPE,
    new_merchant_reference,
    payment_fingerprint,
    validate_idempotency_key,
)
from app.payments.metrics import ProviderCallMetrics
from app.payments.models import PaymentEvent, PaymentObservedCharge, PaymentOperation
from app.payments.provider_client import ProviderClient
from app.payments.states import IllegalTransition, PaymentStatus, assert_transition
from app.payments.submissions import (
    SubmissionNotAuthorized,
    abandon_expired_submission,
    claim_for_lab_resubmit,
    claim_for_submission,
    complete_attempt,
    mark_attempt_dispatched,
)

# Re-export for tests and callers that historically imported from service.
__all__ = [
    "PaymentConflict",
    "PaymentNotFound",
    "PaymentOutcome",
    "abandon_expired_submission",
    "apply_provider_failed",
    "apply_provider_success",
    "apply_provider_unknown",
    "claim_for_lab_resubmit",
    "claim_for_submission",
    "create_or_get_payment",
    "execute_payment",
    "get_payment",
    "payment_audit",
]


class PaymentConflict(Exception):
    pass


class PaymentNotFound(Exception):
    pass


@dataclass
class PaymentOutcome:
    payment: PaymentOperation
    replay: bool
    provider_requests: int = 0
    status_lookups: int = 0
    duplicate_external_charges: int = 0
    metrics: ProviderCallMetrics = field(default_factory=ProviderCallMetrics)
    idempotent_replays: int = 0


def _utcnow() -> datetime:
    return datetime.now(UTC)


def _record_event(
    session: Session, payment_id: UUID, event_type: str, detail: str | None = None
) -> None:
    session.add(
        PaymentEvent(
            payment_operation_id=payment_id,
            event_type=event_type,
            detail=detail,
        )
    )


def _transition(payment: PaymentOperation, target: PaymentStatus) -> None:
    current = PaymentStatus(payment.status)
    assert_transition(current, target)
    payment.status = target.value
    payment.version += 1
    payment.updated_at = _utcnow()
    if target in {PaymentStatus.SUCCEEDED, PaymentStatus.FAILED, PaymentStatus.MANUAL_REVIEW}:
        payment.resolved_at = _utcnow()


def _observe_charge(
    session: Session,
    payment: PaymentOperation,
    *,
    charge_id: UUID,
    amount_minor: int,
    currency: str,
    provider_status: str,
    source: str,
) -> bool:
    """Return True when a new observed-charge row is inserted."""
    existing = session.scalar(
        select(PaymentObservedCharge).where(
            PaymentObservedCharge.payment_operation_id == payment.id,
            PaymentObservedCharge.provider_charge_id == charge_id,
        )
    )
    if existing is not None:
        return False
    try:
        with session.begin_nested():
            session.add(
                PaymentObservedCharge(
                    payment_operation_id=payment.id,
                    provider_charge_id=charge_id,
                    merchant_reference=payment.merchant_reference,
                    amount_minor=amount_minor,
                    currency=currency,
                    provider_status=provider_status,
                    source=source,
                )
            )
            session.flush()
    except IntegrityError:
        return False
    return True


def create_or_get_payment(
    session: Session,
    *,
    idempotency_key: str,
    amount_minor: int,
    currency: str,
    recovery_strategy: str,
    merchant_reference: str | None = None,
) -> tuple[PaymentOperation, bool]:
    validate_idempotency_key(idempotency_key)
    currency = currency.upper()
    fingerprint = payment_fingerprint(amount_minor=amount_minor, currency=currency)
    existing = session.scalar(
        select(PaymentOperation).where(
            PaymentOperation.scope == PAYMENT_SCOPE,
            PaymentOperation.idempotency_key == idempotency_key,
        )
    )
    if existing is not None:
        if existing.request_fingerprint != fingerprint:
            raise PaymentConflict("idempotency key reused with different payload")
        return existing, True

    reference = merchant_reference or new_merchant_reference()
    payment = PaymentOperation(
        scope=PAYMENT_SCOPE,
        idempotency_key=idempotency_key,
        request_fingerprint=fingerprint,
        merchant_reference=reference,
        amount_minor=amount_minor,
        currency=currency,
        status=PaymentStatus.CREATED.value,
        recovery_strategy=recovery_strategy,
        external_discrepancy_status="none",
    )
    session.add(payment)
    try:
        session.flush()
    except IntegrityError as exc:
        session.rollback()
        existing = session.scalar(
            select(PaymentOperation).where(
                PaymentOperation.scope == PAYMENT_SCOPE,
                PaymentOperation.idempotency_key == idempotency_key,
            )
        )
        if existing is None:
            raise PaymentConflict("payment identity conflict") from exc
        if existing.request_fingerprint != fingerprint:
            raise PaymentConflict("idempotency key reused with different payload") from exc
        return existing, True
    _record_event(session, payment.id, "intent_created")
    return payment, False


def apply_provider_success(
    session: Session,
    payment: PaymentOperation,
    *,
    charge_id: UUID,
    provider_status: str = "succeeded",
) -> None:
    if payment.status == PaymentStatus.SUCCEEDED.value:
        _observe_charge(
            session,
            payment,
            charge_id=charge_id,
            amount_minor=payment.amount_minor,
            currency=payment.currency,
            provider_status=provider_status,
            source="charge_response",
        )
        return
    _observe_charge(
        session,
        payment,
        charge_id=charge_id,
        amount_minor=payment.amount_minor,
        currency=payment.currency,
        provider_status=provider_status,
        source="charge_response",
    )
    transitioned = False
    if payment.status == PaymentStatus.SUBMITTING.value:
        _transition(payment, PaymentStatus.SUCCEEDED)
        transitioned = True
    elif payment.status in {PaymentStatus.UNKNOWN.value, PaymentStatus.RECONCILING.value}:
        _transition(payment, PaymentStatus.SUCCEEDED)
        transitioned = True
    payment.provider_charge_id = charge_id
    payment.provider_status = provider_status
    payment.claim_owner = None
    payment.claim_expires_at = None
    payment.last_error = None
    _record_event(session, payment.id, "provider_success", str(charge_id))
    # Atomic outbox insert in the same transaction (default). Direct mode skips.
    settings = Settings()
    if transitioned and settings.payment_publication_mode != "direct":
        enqueue_payment_succeeded(session, payment)


def apply_provider_unknown(session: Session, payment: PaymentOperation, *, error: str) -> None:
    if payment.status == PaymentStatus.SUCCEEDED.value:
        return
    if payment.status == PaymentStatus.SUBMITTING.value:
        _transition(payment, PaymentStatus.UNKNOWN)
    payment.last_error = error
    payment.claim_owner = None
    payment.claim_expires_at = None
    payment.next_reconciliation_at = _utcnow()
    _record_event(session, payment.id, "provider_unknown", error)


def apply_provider_failed(session: Session, payment: PaymentOperation, *, error: str) -> None:
    if payment.status == PaymentStatus.SUCCEEDED.value:
        return
    if payment.status == PaymentStatus.SUBMITTING.value:
        _transition(payment, PaymentStatus.FAILED)
    payment.last_error = error
    payment.claim_owner = None
    payment.claim_expires_at = None
    _record_event(session, payment.id, "provider_failed", error)


def execute_payment(
    *,
    idempotency_key: str,
    amount_minor: int,
    currency: str,
    recovery_strategy: str = "conservative",
    fault_mode: str | None = None,
    provider: ProviderClient | None = None,
    crash_after: str | None = None,
    metrics: ProviderCallMetrics | None = None,
) -> PaymentOutcome:
    """Full payment workflow with strategy-specific recovery behavior.

    crash_after values (laboratory):
      AFTER_LOCAL_INTENT_COMMIT
      AFTER_SUBMISSION_CLAIM_BEFORE_HTTP
      BEFORE_PROVIDER_REQUEST (alias: after dispatch mark, before HTTP)
      AFTER_PROVIDER_COMMIT_BEFORE_LOCAL_RESULT
    """
    call_metrics = metrics or ProviderCallMetrics()
    client = provider or ProviderClient(metrics=call_metrics)
    if provider is not None and provider.metrics is None:
        client.metrics = call_metrics
    owner = f"worker-{uuid4().hex[:8]}"
    idempotent_replays = 0

    with SessionLocal() as session:
        payment, replay = create_or_get_payment(
            session,
            idempotency_key=idempotency_key,
            amount_minor=amount_minor,
            currency=currency,
            recovery_strategy=recovery_strategy,
        )
        session.commit()
        session.refresh(payment)
        if crash_after == "AFTER_LOCAL_INTENT_COMMIT":
            raise RuntimeError("lab crash AFTER_LOCAL_INTENT_COMMIT")
        if replay and payment.status in {
            PaymentStatus.SUCCEEDED.value,
            PaymentStatus.FAILED.value,
            PaymentStatus.UNKNOWN.value,
            PaymentStatus.RECONCILING.value,
            PaymentStatus.MANUAL_REVIEW.value,
            PaymentStatus.SUBMITTING.value,
        }:
            return PaymentOutcome(
                payment=payment, replay=True, metrics=call_metrics
            )

    # Submission claim
    try:
        with SessionLocal() as session:
            payment, attempt = claim_for_submission(session, payment.id, owner=owner)
            session.commit()
            session.refresh(payment)
            session.refresh(attempt)
            payment_id = payment.id
            attempt_id = attempt.id
            merchant_reference = payment.merchant_reference
            fingerprint = payment.request_fingerprint
            amount = payment.amount_minor
            curr = payment.currency
            strategy = payment.recovery_strategy
    except SubmissionNotAuthorized:
        with SessionLocal() as session:
            row = session.get(PaymentOperation, payment.id)
            assert row is not None
            session.refresh(row)
            return PaymentOutcome(
                payment=row,
                replay=False,
                metrics=call_metrics,
            )

    if crash_after == "AFTER_SUBMISSION_CLAIM_BEFORE_HTTP":
        raise RuntimeError("lab crash AFTER_SUBMISSION_CLAIM_BEFORE_HTTP")

    with SessionLocal() as session:
        mark_attempt_dispatched(session, attempt_id)
        session.commit()

    if crash_after in {"BEFORE_PROVIDER_REQUEST", "AFTER_DISPATCH_BEFORE_HTTP"}:
        raise RuntimeError("lab crash BEFORE_PROVIDER_REQUEST")

    send_provider_key = strategy == "provider_idempotent"
    result = client.create_charge(
        merchant_reference=merchant_reference,
        amount_minor=amount,
        currency=curr,
        request_fingerprint=fingerprint,
        idempotency_key=idempotency_key if send_provider_key else None,
        fault_mode=fault_mode,
        purpose="normal_submission",
    )
    if result.idempotent_replay:
        idempotent_replays += 1

    if result.ok and result.charge_id is not None:
        if crash_after == "AFTER_PROVIDER_COMMIT_BEFORE_LOCAL_RESULT":
            raise RuntimeError("lab crash AFTER_PROVIDER_COMMIT_BEFORE_LOCAL_RESULT")
        settings = Settings()
        with SessionLocal() as session:
            row = session.get(PaymentOperation, payment_id)
            assert row is not None
            apply_provider_success(session, row, charge_id=result.charge_id)
            complete_attempt(session, attempt_id, provider_charge_id=result.charge_id)
            session.commit()
            session.refresh(row)
            payment_snap = {
                "id": str(row.id),
                "merchant_reference": row.merchant_reference,
                "amount_minor": row.amount_minor,
                "currency": row.currency,
                "version": row.version,
                "status": row.status,
            }
            event_id = str(stable_payment_succeeded_event_id(row.id))
        # Crash barriers after durable payment (+ outbox when mode=outbox) commit.
        if (
            settings.experiment_006_lab
            and settings.experiment_006_crash_after == "AFTER_OUTBOX_COMMIT"
        ):
            maybe_lab_crash("AFTER_OUTBOX_COMMIT", event_id=event_id)
        if crash_after == "AFTER_OUTBOX_COMMIT":
            raise RuntimeError("lab crash AFTER_OUTBOX_COMMIT")
        if settings.payment_publication_mode == "direct":
            if crash_after == "AFTER_PAYMENT_COMMIT_BEFORE_DIRECT_PUBLISH":
                raise RuntimeError("lab crash AFTER_PAYMENT_COMMIT_BEFORE_DIRECT_PUBLISH")
            if (
                settings.experiment_006_lab
                and settings.experiment_006_crash_after
                == "AFTER_PAYMENT_COMMIT_BEFORE_DIRECT_PUBLISH"
            ):
                maybe_lab_crash(
                    "AFTER_PAYMENT_COMMIT_BEFORE_DIRECT_PUBLISH",
                    event_id=event_id,
                )
            publish_from_snapshot(payment_snap, hard_exit=True)
        with SessionLocal() as session:
            row = session.get(PaymentOperation, payment_id)
            assert row is not None
            session.refresh(row)
            snap = call_metrics.snapshot()
            return PaymentOutcome(
                payment=row,
                replay=replay,
                provider_requests=snap["provider_charge_submissions"],
                status_lookups=snap["provider_status_lookups"],
                metrics=call_metrics,
                idempotent_replays=idempotent_replays,
            )

    if result.status_code == 502:
        with SessionLocal() as session:
            row = session.get(PaymentOperation, payment_id)
            assert row is not None
            apply_provider_failed(
                session, row, error=result.error or "provider_pre_commit_failure"
            )
            complete_attempt(session, attempt_id)
            session.commit()
            session.refresh(row)
            snap = call_metrics.snapshot()
            return PaymentOutcome(
                payment=row,
                replay=replay,
                provider_requests=snap["provider_charge_submissions"],
                status_lookups=snap["provider_status_lookups"],
                metrics=call_metrics,
                idempotent_replays=idempotent_replays,
            )

    with SessionLocal() as session:
        row = session.get(PaymentOperation, payment_id)
        assert row is not None
        apply_provider_unknown(session, row, error=result.error or "ambiguous")
        complete_attempt(session, attempt_id)
        session.commit()

    if strategy == "blind_retry":
        return _blind_retry(
            payment_id=payment_id,
            client=client,
            fault_mode=fault_mode,
            replay=replay,
            idempotency_key=idempotency_key,
            metrics=call_metrics,
            idempotent_replays=idempotent_replays,
        )
    if strategy == "lookup_then_retry":
        return _lookup_then_retry(
            payment_id=payment_id,
            client=client,
            fault_mode=fault_mode,
            replay=replay,
            unsafe_not_found_retry=True,
            idempotency_key=idempotency_key,
            metrics=call_metrics,
            idempotent_replays=idempotent_replays,
        )

    with SessionLocal() as session:
        row = session.get(PaymentOperation, payment_id)
        assert row is not None
        session.refresh(row)
        snap = call_metrics.snapshot()
        return PaymentOutcome(
            payment=row,
            replay=replay,
            provider_requests=snap["provider_charge_submissions"],
            status_lookups=snap["provider_status_lookups"],
            metrics=call_metrics,
            idempotent_replays=idempotent_replays,
        )


def _blind_retry(
    *,
    payment_id: UUID,
    client: ProviderClient,
    fault_mode: str | None,
    replay: bool,
    idempotency_key: str,
    metrics: ProviderCallMetrics,
    idempotent_replays: int,
) -> PaymentOutcome:
    """UNSAFE laboratory strategy: explicit resubmit after known ambiguous timeout."""
    owner = f"blind-{uuid4().hex[:6]}"
    with SessionLocal() as session:
        payment, attempt = claim_for_lab_resubmit(session, payment_id, owner=owner)
        session.commit()
        session.refresh(payment)
        session.refresh(attempt)
        attempt_id = attempt.id
        merchant_reference = payment.merchant_reference
        fingerprint = payment.request_fingerprint
        amount = payment.amount_minor
        curr = payment.currency

    with SessionLocal() as session:
        mark_attempt_dispatched(session, attempt_id)
        session.commit()

    retry_fault = None
    if fault_mode and not fault_mode.startswith("lose_response"):
        retry_fault = fault_mode
    result = client.create_charge(
        merchant_reference=merchant_reference,
        amount_minor=amount,
        currency=curr,
        request_fingerprint=fingerprint,
        fault_mode=retry_fault,
        purpose="blind_retry",
    )
    if result.idempotent_replay:
        idempotent_replays += 1

    # Lab include_hidden is tagged separately; production-like reconcile never uses it.
    lab = Settings().experiment_005_lab
    lookup = client.lookup_by_reference(
        merchant_reference,
        include_hidden=lab,
        purpose="laboratory_inspection" if lab else "lookup_before_retry",
    )
    with SessionLocal() as session:
        row = session.get(PaymentOperation, payment_id)
        assert row is not None
        payment = row
        if lookup.ok and lookup.charges:
            for item in lookup.charges:
                _observe_charge(
                    session,
                    payment,
                    charge_id=UUID(str(item["id"])),
                    amount_minor=int(item["amount_minor"]),
                    currency=str(item["currency"]),
                    provider_status=str(item["status"]),
                    source="blind_retry_audit",
                )
            if len(lookup.charges) > 1:
                if payment.status != PaymentStatus.MANUAL_REVIEW.value:
                    try:
                        _transition(payment, PaymentStatus.MANUAL_REVIEW)
                    except IllegalTransition:
                        pass
                payment.last_error = "multiple_provider_charges"
                payment.claim_owner = None
                payment.claim_expires_at = None
            elif result.ok and result.charge_id is not None:
                apply_provider_success(session, payment, charge_id=result.charge_id)
            complete_attempt(
                session,
                attempt_id,
                provider_charge_id=result.charge_id if result.ok else None,
            )
        elif result.ok and result.charge_id is not None:
            apply_provider_success(session, payment, charge_id=result.charge_id)
            complete_attempt(session, attempt_id, provider_charge_id=result.charge_id)
        else:
            apply_provider_unknown(session, payment, error=result.error or "blind_retry_failed")
            complete_attempt(session, attempt_id)
        session.commit()
        session.refresh(payment)
        dups = _count_duplicate_observations(session, payment.id)
        snap = metrics.snapshot()
        return PaymentOutcome(
            payment=payment,
            replay=replay,
            provider_requests=snap["provider_charge_submissions"],
            status_lookups=snap["provider_status_lookups"],
            duplicate_external_charges=dups,
            metrics=metrics,
            idempotent_replays=idempotent_replays,
        )


def _lookup_then_retry(
    *,
    payment_id: UUID,
    client: ProviderClient,
    fault_mode: str | None,
    replay: bool,
    unsafe_not_found_retry: bool,
    idempotency_key: str,
    metrics: ProviderCallMetrics,
    idempotent_replays: int,
) -> PaymentOutcome:
    with SessionLocal() as session:
        payment = session.get(PaymentOperation, payment_id)
        assert payment is not None
        merchant_reference = payment.merchant_reference

    lookup = client.lookup_by_reference(
        merchant_reference, purpose="lookup_before_retry"
    )
    with SessionLocal() as session:
        payment = session.get(PaymentOperation, payment_id)
        assert payment is not None
        if lookup.ok and lookup.charges:
            for item in lookup.charges:
                _observe_charge(
                    session,
                    payment,
                    charge_id=UUID(str(item["id"])),
                    amount_minor=int(item["amount_minor"]),
                    currency=str(item["currency"]),
                    provider_status=str(item["status"]),
                    source="lookup",
                )
            if len(lookup.charges) > 1:
                if payment.status != PaymentStatus.MANUAL_REVIEW.value:
                    try:
                        _transition(payment, PaymentStatus.MANUAL_REVIEW)
                    except IllegalTransition:
                        pass
                payment.last_error = "multiple_provider_charges"
            else:
                charge_id = UUID(str(lookup.charges[0]["id"]))
                apply_provider_success(session, payment, charge_id=charge_id)
            session.commit()
            session.refresh(payment)
            snap = metrics.snapshot()
            return PaymentOutcome(
                payment=payment,
                replay=replay,
                provider_requests=snap["provider_charge_submissions"],
                status_lookups=snap["provider_status_lookups"],
                duplicate_external_charges=max(0, len(lookup.charges) - 1),
                metrics=metrics,
                idempotent_replays=idempotent_replays,
            )
        _record_event(session, payment.id, "lookup_empty", lookup.error)
        session.commit()

    if unsafe_not_found_retry and lookup.ok and not lookup.charges:
        retry_fault = None
        if fault_mode and not fault_mode.startswith("lose_response"):
            retry_fault = fault_mode
        return _blind_retry(
            payment_id=payment_id,
            client=client,
            fault_mode=retry_fault,
            replay=replay,
            idempotency_key=idempotency_key,
            metrics=metrics,
            idempotent_replays=idempotent_replays,
        )

    with SessionLocal() as session:
        payment = session.get(PaymentOperation, payment_id)
        assert payment is not None
        snap = metrics.snapshot()
        return PaymentOutcome(
            payment=payment,
            replay=replay,
            provider_requests=snap["provider_charge_submissions"],
            status_lookups=snap["provider_status_lookups"],
            metrics=metrics,
            idempotent_replays=idempotent_replays,
        )


def _count_duplicate_observations(session: Session, payment_id: UUID) -> int:
    rows = list(
        session.scalars(
            select(PaymentObservedCharge).where(
                PaymentObservedCharge.payment_operation_id == payment_id
            )
        )
    )
    return max(0, len(rows) - 1)


def get_payment(session: Session, payment_id: UUID) -> PaymentOperation:
    payment = session.get(PaymentOperation, payment_id)
    if payment is None:
        raise PaymentNotFound()
    return payment


def payment_audit(session: Session, payment_id: UUID) -> dict[str, Any]:
    payment = get_payment(session, payment_id)
    observed = list(
        session.scalars(
            select(PaymentObservedCharge).where(
                PaymentObservedCharge.payment_operation_id == payment_id
            )
        )
    )
    events = list(
        session.scalars(
            select(PaymentEvent)
            .where(PaymentEvent.payment_operation_id == payment_id)
            .order_by(PaymentEvent.created_at.asc())
        )
    )
    return {
        "payment_operation_id": str(payment.id),
        "idempotency_key": payment.idempotency_key,
        "merchant_reference": payment.merchant_reference,
        "status": payment.status,
        "external_discrepancy_status": payment.external_discrepancy_status,
        "attempt_count": payment.attempt_count,
        "provider_charge_id": (
            str(payment.provider_charge_id) if payment.provider_charge_id else None
        ),
        "observed_charges": [
            {
                "provider_charge_id": str(row.provider_charge_id),
                "amount_minor": row.amount_minor,
                "currency": row.currency,
                "provider_status": row.provider_status,
                "source": row.source,
            }
            for row in observed
        ],
        "duplicate_external_charges": max(0, len(observed) - 1),
        "events": [
            {
                "event_type": event.event_type,
                "detail": event.detail,
                "created_at": event.created_at.isoformat(),
            }
            for event in events
        ],
        "accounting_boundary": (
            "PaymentOperation is not Experiment 002 ledger settlement; "
            "external provider charges are tracked separately."
        ),
    }
