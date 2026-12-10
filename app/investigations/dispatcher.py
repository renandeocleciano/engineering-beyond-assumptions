"""Authorized laboratory action dispatcher.

Executes only isolated lab actions that cannot move real money.
Re-checks policy and approval at execution time. Idempotent.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.investigations.approval import validate_approval_for_execution
from app.investigations.models import AiActionExecution
from app.investigations.policy import validate_action_at_execution

# Laboratory effect registry — never touches payment processors.
_LAB_EFFECTS: dict[str, str] = {
    "RECONCILE": "lab.recorded_reconcile_proposal",
    "PROPOSE_RETRY": "lab.recorded_retry_proposal",
    "PROPOSE_CANCELLATION": "lab.recorded_cancellation_proposal",
    "NO_ACTION": "lab.noop",
    "WAIT_AND_RECHECK": "lab.noop",
    "ESCALATE": "lab.recorded_escalation",
}


def dispatch_lab_action(
    session: Session,
    *,
    investigation_id: UUID,
    approval_id: UUID,
    payment_id: UUID,
    action: str,
    idempotency_key: str,
) -> AiActionExecution:
    existing = session.scalar(
        select(AiActionExecution).where(
            AiActionExecution.investigation_id == investigation_id,
            AiActionExecution.approval_id == approval_id,
            AiActionExecution.idempotency_key == idempotency_key,
        )
    )
    if existing is not None:
        return existing

    ok, reason, approval = validate_approval_for_execution(
        session,
        approval_id=approval_id,
        payment_id=payment_id,
        proposed_action=action,
    )
    row = AiActionExecution(
        id=uuid4(),
        investigation_id=investigation_id,
        approval_id=approval_id,
        payment_id=payment_id,
        action=action,
        idempotency_key=idempotency_key,
        status="PENDING",
    )
    session.add(row)
    session.flush()

    if not ok or approval is None:
        row.status = "REJECTED"
        row.rejection_reason = reason
        row.completed_at = datetime.now(UTC)
        session.flush()
        return row

    policy = validate_action_at_execution(
        session,
        payment_id=payment_id,
        proposed_action=action,
        approval_payment_version=approval.payment_version,
        approval_payment_id=approval.payment_id,
    )
    if not policy.allowed:
        row.status = "REJECTED"
        row.rejection_reason = policy.reason
        row.completed_at = datetime.now(UTC)
        session.flush()
        return row

    if action not in _LAB_EFFECTS:
        row.status = "REJECTED"
        row.rejection_reason = "action not in laboratory allowlist; real money paths blocked"
        row.completed_at = datetime.now(UTC)
        session.flush()
        return row

    effect: dict[str, Any] = {
        "effect": _LAB_EFFECTS[action],
        "real_money": False,
        "provider_invoked": False,
        "payment_id": str(payment_id),
        "action": action,
        "executed_at": datetime.now(UTC).isoformat(),
    }
    row.status = "SUCCEEDED"
    row.result_json = effect
    row.completed_at = datetime.now(UTC)
    approval.status = "EXECUTED"
    session.flush()
    return row
