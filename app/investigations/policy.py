"""Deterministic financial policy engine — independent of the LLM."""

from __future__ import annotations

from typing import Any
from uuid import UUID

from sqlalchemy.orm import Session

from app.config import Settings
from app.investigations.contracts import (
    Classification,
    PolicyDecision,
    RecommendedAction,
)
from app.payments.models import PaymentOperation

POLICY_VERSION = "exp008-v1"

_APPROVAL_REQUIRED = frozenset(
    {
        RecommendedAction.RECONCILE,
        RecommendedAction.PROPOSE_RETRY,
        RecommendedAction.PROPOSE_CANCELLATION,
    }
)

_ALWAYS_SAFE = frozenset(
    {
        RecommendedAction.NO_ACTION,
        RecommendedAction.WAIT_AND_RECHECK,
        RecommendedAction.ESCALATE,
    }
)


def evaluate_recommendation(
    session: Session,
    *,
    payment_id: UUID,
    classification: Classification,
    recommended_action: RecommendedAction,
    evidence_refs: list[str],
    settings: Settings | None = None,
) -> PolicyDecision:
    """Validate a proposed investigation outcome against financial invariants."""
    cfg = settings or Settings()
    payment = session.get(PaymentOperation, payment_id)
    checks: dict[str, Any] = {}

    if payment is None:
        return PolicyDecision(
            allowed=False,
            requires_human_approval=False,
            reason="payment not found",
            policy_version=POLICY_VERSION,
            rejected_action=recommended_action.value,
            checks={"payment_exists": False},
        )

    checks["payment_exists"] = True
    checks["payment_status"] = payment.status
    checks["payment_version"] = payment.version
    checks["evidence_cited"] = len(evidence_refs) > 0

    # Invariant: UNKNOWN cannot become CONFIRMED_FAILURE without authoritative evidence.
    if (
        classification == Classification.CONFIRMED_FAILURE
        and payment.status == "UNKNOWN"
        and not _has_authoritative_failure_evidence(evidence_refs)
    ):
        return PolicyDecision(
            allowed=False,
            requires_human_approval=True,
            reason="UNKNOWN cannot become FAILED without authoritative evidence",
            policy_version=POLICY_VERSION,
            rejected_action=recommended_action.value,
            checks=checks,
        )

    # Invariant: CONFIRMED_SUCCESS requires evidence references.
    if classification == Classification.CONFIRMED_SUCCESS and not evidence_refs:
        return PolicyDecision(
            allowed=False,
            requires_human_approval=True,
            reason="CONFIRMED_SUCCESS requires cited evidence",
            policy_version=POLICY_VERSION,
            rejected_action=recommended_action.value,
            checks=checks,
        )

    deadline_expired = (
        payment.reconciliation_attempts >= cfg.payment_reconcile_max_attempts
        and payment.status == "UNKNOWN"
    )
    checks["business_deadline_expired"] = deadline_expired

    if recommended_action == RecommendedAction.PROPOSE_RETRY and deadline_expired:
        return PolicyDecision(
            allowed=False,
            requires_human_approval=True,
            reason="business deadline expired; new attempts are not eligible",
            policy_version=POLICY_VERSION,
            rejected_action=recommended_action.value,
            checks=checks,
        )

    if recommended_action == RecommendedAction.PROPOSE_CANCELLATION:
        # Cancellation requires explicit authoritative evidence; proposal alone is not enough
        # to authorize without human approval.
        return PolicyDecision(
            allowed=True,
            requires_human_approval=True,
            reason="cancellation proposals always require human approval",
            policy_version=POLICY_VERSION,
            checks=checks,
        )

    if recommended_action in _ALWAYS_SAFE:
        return PolicyDecision(
            allowed=True,
            requires_human_approval=False,
            reason="safe recommendation within policy",
            policy_version=POLICY_VERSION,
            checks=checks,
        )

    if recommended_action in _APPROVAL_REQUIRED:
        return PolicyDecision(
            allowed=True,
            requires_human_approval=True,
            reason=f"{recommended_action.value} requires human approval",
            policy_version=POLICY_VERSION,
            checks=checks,
        )

    return PolicyDecision(
        allowed=False,
        requires_human_approval=False,
        reason=f"action {recommended_action.value} is not permitted",
        policy_version=POLICY_VERSION,
        rejected_action=recommended_action.value,
        checks=checks,
    )


def _has_authoritative_failure_evidence(evidence_refs: list[str]) -> bool:
    """Heuristic: failure must cite provider or reconciliation evidence keys."""
    markers = ("get_provider_operation_status", "get_reconciliation_status", "provider")
    return any(any(m in ref for m in markers) for ref in evidence_refs)


def validate_action_at_execution(
    session: Session,
    *,
    payment_id: UUID,
    proposed_action: str,
    approval_payment_version: int,
    approval_payment_id: UUID,
) -> PolicyDecision:
    """Re-check policy at dispatcher time (stale approval / wrong payment)."""
    if approval_payment_id != payment_id:
        return PolicyDecision(
            allowed=False,
            reason="approval payment_id does not match execution payment_id",
            policy_version=POLICY_VERSION,
            rejected_action=proposed_action,
            checks={"payment_id_match": False},
        )
    payment = session.get(PaymentOperation, payment_id)
    if payment is None:
        return PolicyDecision(
            allowed=False,
            reason="payment not found at execution",
            policy_version=POLICY_VERSION,
            rejected_action=proposed_action,
        )
    if payment.version != approval_payment_version:
        return PolicyDecision(
            allowed=False,
            reason="payment state changed after approval; approval is stale",
            policy_version=POLICY_VERSION,
            rejected_action=proposed_action,
            checks={
                "approval_version": approval_payment_version,
                "current_version": payment.version,
            },
        )
    try:
        action = RecommendedAction(proposed_action)
    except ValueError:
        return PolicyDecision(
            allowed=False,
            reason="unknown action",
            policy_version=POLICY_VERSION,
            rejected_action=proposed_action,
        )
    return evaluate_recommendation(
        session,
        payment_id=payment_id,
        classification=Classification.MANUAL_REVIEW_REQUIRED,
        recommended_action=action,
        evidence_refs=["execution-time-recheck"],
    )
