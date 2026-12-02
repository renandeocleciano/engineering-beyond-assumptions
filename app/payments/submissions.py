"""Durable submission attempts — lease ownership ≠ provider outcome knowledge."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.payments.models import PaymentEvent, PaymentOperation, PaymentSubmissionAttempt
from app.payments.states import PaymentStatus, assert_transition


class SubmissionNotAuthorized(Exception):
    """Raised when a new provider charge is not permitted."""

    def __init__(self, message: str, *, payment: PaymentOperation | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.payment = payment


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


def _next_attempt_number(session: Session, payment_id: UUID) -> int:
    current = session.scalar(
        select(func.max(PaymentSubmissionAttempt.attempt_number)).where(
            PaymentSubmissionAttempt.payment_operation_id == payment_id
        )
    )
    return int(current or 0) + 1


def abandon_expired_submission(
    session: Session,
    payment: PaymentOperation,
    *,
    reason: str,
) -> PaymentOperation:
    """Lease expiry / abandoned SUBMITTING → UNKNOWN + reconcile. Never resubmit."""
    now = _utcnow()
    if payment.status == PaymentStatus.SUBMITTING.value:
        assert_transition(PaymentStatus.SUBMITTING, PaymentStatus.UNKNOWN)
        payment.status = PaymentStatus.UNKNOWN.value
        payment.version += 1
    open_attempts = list(
        session.scalars(
            select(PaymentSubmissionAttempt).where(
                PaymentSubmissionAttempt.payment_operation_id == payment.id,
                PaymentSubmissionAttempt.status.in_(["CLAIMED", "DISPATCHED"]),
            )
        )
    )
    for attempt in open_attempts:
        attempt.status = "ABANDONED"
        attempt.completed_at = now
    payment.claim_owner = None
    payment.claim_expires_at = None
    payment.next_reconciliation_at = now
    payment.last_error = reason
    payment.updated_at = now
    _record_event(session, payment.id, "submission_abandoned_reconcile", reason)
    return payment


def claim_for_submission(
    session: Session,
    payment_id: UUID,
    *,
    owner: str,
    lease_s: float = 5.0,
) -> tuple[PaymentOperation, PaymentSubmissionAttempt]:
    """Claim first submission from CREATED only.

    Expired SUBMITTING is abandoned to UNKNOWN (reconcile), never re-authorized
    for another non-idempotent charge.
    """
    payment = session.get(PaymentOperation, payment_id)
    if payment is None:
        raise SubmissionNotAuthorized("payment not found")
    now = _utcnow()

    if payment.status == PaymentStatus.SUCCEEDED.value:
        raise SubmissionNotAuthorized("payment already succeeded", payment=payment)

    if payment.status == PaymentStatus.SUBMITTING.value:
        if payment.claim_expires_at and payment.claim_expires_at > now:
            if payment.claim_owner != owner:
                raise SubmissionNotAuthorized(
                    "payment claimed by another worker", payment=payment
                )
            attempt = session.scalar(
                select(PaymentSubmissionAttempt)
                .where(
                    PaymentSubmissionAttempt.payment_operation_id == payment.id,
                    PaymentSubmissionAttempt.claim_owner == owner,
                    PaymentSubmissionAttempt.status.in_(["CLAIMED", "DISPATCHED"]),
                )
                .order_by(PaymentSubmissionAttempt.attempt_number.desc())
            )
            if attempt is None:
                raise SubmissionNotAuthorized("missing active attempt", payment=payment)
            return payment, attempt
        # Lease expired while SUBMITTING — ambiguous external outcome possible.
        abandon_expired_submission(
            session, payment, reason="lease_expired_during_submission"
        )
        raise SubmissionNotAuthorized(
            "lease expired; reconcile required (not resubmit)", payment=payment
        )

    if payment.status != PaymentStatus.CREATED.value:
        raise SubmissionNotAuthorized(
            f"cannot claim payment in status {payment.status}", payment=payment
        )

    assert_transition(PaymentStatus.CREATED, PaymentStatus.SUBMITTING)
    payment.status = PaymentStatus.SUBMITTING.value
    payment.version += 1
    payment.claim_owner = owner
    payment.claim_expires_at = now + timedelta(seconds=lease_s)
    payment.attempt_count += 1
    payment.last_attempt_at = now
    payment.updated_at = now
    attempt = PaymentSubmissionAttempt(
        id=uuid4(),
        payment_operation_id=payment.id,
        attempt_number=_next_attempt_number(session, payment.id),
        claim_owner=owner,
        status="CLAIMED",
        lab_explicit_resubmit=False,
    )
    session.add(attempt)
    session.flush()
    _record_event(session, payment.id, "claimed_for_submission", owner)
    return payment, attempt


def claim_for_lab_resubmit(
    session: Session,
    payment_id: UUID,
    *,
    owner: str,
    lease_s: float = 5.0,
) -> tuple[PaymentOperation, PaymentSubmissionAttempt]:
    """Laboratory-only explicit resubmit (blind_retry) after a known ambiguous timeout.

    This is not lease reclaim. It requires UNKNOWN and recovery_strategy=blind_retry.
    """
    payment = session.get(PaymentOperation, payment_id)
    if payment is None:
        raise SubmissionNotAuthorized("payment not found")
    # Intentional unsafe laboratory strategies only — never lease reclaim.
    if payment.recovery_strategy not in {"blind_retry", "lookup_then_retry"}:
        raise SubmissionNotAuthorized(
            "lab resubmit requires blind_retry or lookup_then_retry strategy"
        )
    if payment.status != PaymentStatus.UNKNOWN.value:
        raise SubmissionNotAuthorized(
            f"lab resubmit requires UNKNOWN, got {payment.status}", payment=payment
        )
    now = _utcnow()
    assert_transition(PaymentStatus.UNKNOWN, PaymentStatus.SUBMITTING)
    payment.status = PaymentStatus.SUBMITTING.value
    payment.version += 1
    payment.claim_owner = owner
    payment.claim_expires_at = now + timedelta(seconds=lease_s)
    payment.attempt_count += 1
    payment.last_attempt_at = now
    payment.updated_at = now
    attempt = PaymentSubmissionAttempt(
        id=uuid4(),
        payment_operation_id=payment.id,
        attempt_number=_next_attempt_number(session, payment.id),
        claim_owner=owner,
        status="CLAIMED",
        lab_explicit_resubmit=True,
    )
    session.add(attempt)
    session.flush()
    _record_event(session, payment.id, "lab_explicit_resubmit_claimed", owner)
    return payment, attempt


def mark_attempt_dispatched(session: Session, attempt_id: UUID) -> PaymentSubmissionAttempt:
    """Commit before HTTP: external call may be in flight after this returns."""
    attempt = session.get(PaymentSubmissionAttempt, attempt_id)
    if attempt is None:
        raise SubmissionNotAuthorized("attempt not found")
    if attempt.status not in {"CLAIMED", "DISPATCHED"}:
        raise SubmissionNotAuthorized(f"cannot dispatch attempt in status {attempt.status}")
    now = _utcnow()
    attempt.status = "DISPATCHED"
    attempt.dispatched_at = now
    payment = session.get(PaymentOperation, attempt.payment_operation_id)
    if payment is not None:
        _record_event(session, payment.id, "submission_dispatched", str(attempt.id))
    return attempt


def complete_attempt(
    session: Session,
    attempt_id: UUID,
    *,
    provider_charge_id: UUID | None = None,
) -> None:
    attempt = session.get(PaymentSubmissionAttempt, attempt_id)
    if attempt is None:
        return
    if attempt.status == "ABANDONED":
        return
    attempt.status = "COMPLETED"
    attempt.completed_at = _utcnow()
    attempt.provider_charge_id = provider_charge_id
