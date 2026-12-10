"""Durable human-in-the-loop approval workflow."""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import Settings
from app.investigations.models import AiApprovalRequest, AiEvidence
from app.investigations.policy import POLICY_VERSION
from app.payments.models import PaymentOperation


def evidence_hash_for_investigation(session: Session, investigation_id: UUID) -> str:
    rows = session.scalars(
        select(AiEvidence)
        .where(AiEvidence.investigation_id == investigation_id)
        .order_by(AiEvidence.created_at)
    ).all()
    payload = [{"key": r.evidence_key, "hash": r.content_hash} for r in rows]
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()


def create_approval_request(
    session: Session,
    *,
    investigation_id: UUID,
    payment_id: UUID,
    proposed_action: str,
    settings: Settings | None = None,
) -> AiApprovalRequest:
    cfg = settings or Settings()
    payment = session.get(PaymentOperation, payment_id)
    if payment is None:
        raise ValueError("payment not found")
    ehash = evidence_hash_for_investigation(session, investigation_id)
    row = AiApprovalRequest(
        id=uuid4(),
        investigation_id=investigation_id,
        payment_id=payment_id,
        proposed_action=proposed_action,
        evidence_hash=ehash,
        policy_version=POLICY_VERSION,
        payment_version=payment.version,
        status="PENDING",
        expires_at=datetime.now(UTC) + timedelta(seconds=cfg.experiment_008_approval_ttl_s),
    )
    session.add(row)
    session.flush()
    return row


def approve_request(
    session: Session,
    *,
    approval_id: UUID,
    approver_identity: str,
    expected_payment_id: UUID | None = None,
    expected_action: str | None = None,
) -> AiApprovalRequest:
    row = session.get(AiApprovalRequest, approval_id)
    if row is None:
        raise ValueError("approval not found")
    _expire_if_needed(row)
    if row.status != "PENDING":
        raise ValueError(f"approval status is {row.status}")
    if expected_payment_id is not None and row.payment_id != expected_payment_id:
        raise ValueError("approval payment mismatch")
    if expected_action is not None and row.proposed_action != expected_action:
        raise ValueError("approval action mismatch")
    row.status = "APPROVED"
    row.approver_identity = approver_identity
    row.approved_at = datetime.now(UTC)
    session.flush()
    return row


def reject_request(session: Session, *, approval_id: UUID, reason: str) -> AiApprovalRequest:
    row = session.get(AiApprovalRequest, approval_id)
    if row is None:
        raise ValueError("approval not found")
    row.status = "REJECTED"
    row.invalidation_reason = reason
    session.flush()
    return row


def validate_approval_for_execution(
    session: Session,
    *,
    approval_id: UUID,
    payment_id: UUID,
    proposed_action: str,
) -> tuple[bool, str, AiApprovalRequest | None]:
    row = session.get(AiApprovalRequest, approval_id)
    if row is None:
        return False, "missing approval", None
    _expire_if_needed(row)
    if row.status == "EXPIRED":
        return False, "expired approval", row
    if row.status == "INVALIDATED":
        return False, row.invalidation_reason or "invalidated approval", row
    if row.status != "APPROVED":
        return False, f"approval status is {row.status}", row
    if row.payment_id != payment_id:
        return False, "approval for a different payment", row
    if row.proposed_action != proposed_action:
        return False, "approval for a modified action", row
    payment = session.get(PaymentOperation, payment_id)
    if payment is None:
        return False, "payment not found", row
    if payment.version != row.payment_version:
        row.status = "INVALIDATED"
        row.invalidation_reason = "payment state changed after approval"
        session.flush()
        return False, "state change after approval", row
    # Evidence drift invalidates approval.
    current_hash = evidence_hash_for_investigation(session, row.investigation_id)
    if current_hash != row.evidence_hash:
        row.status = "INVALIDATED"
        row.invalidation_reason = "evidence snapshot changed after approval"
        session.flush()
        return False, "evidence changed after approval", row
    return True, "ok", row


def _expire_if_needed(row: AiApprovalRequest) -> None:
    if row.status == "PENDING" and row.expires_at <= datetime.now(UTC):
        row.status = "EXPIRED"
        row.invalidation_reason = "approval TTL elapsed"
