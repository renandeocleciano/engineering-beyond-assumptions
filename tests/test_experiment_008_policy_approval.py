"""Policy engine and human approval enforcement."""

from __future__ import annotations

import os
from collections.abc import Iterator
from uuid import uuid4

import pytest
from sqlalchemy.orm import Session

from app.config import Settings
from app.db import SessionLocal, engine
from app.investigations.approval import (
    approve_request,
    create_approval_request,
    validate_approval_for_execution,
)
from app.investigations.contracts import Classification, RecommendedAction
from app.investigations.dispatcher import dispatch_lab_action
from app.investigations.models import AiInvestigation
from app.investigations.policy import evaluate_recommendation
from app.laboratory import reset_experiment_008_state
from experiments.experiment_008.seed import bump_payment_version, seed_payment_from_case

pytestmark = pytest.mark.postgres


@pytest.fixture
def session() -> Iterator[Session]:
    if not os.environ.get("DATABASE_URL"):
        pytest.skip("set DATABASE_URL to a migrated PostgreSQL database")
    reset_experiment_008_state(engine)
    with SessionLocal() as s:
        yield s
        s.rollback()


def test_unknown_cannot_become_failed_without_evidence(session: Session) -> None:
    payment = seed_payment_from_case(session, {"status": "UNKNOWN", "merchant_reference": "pol-1"})
    session.commit()
    decision = evaluate_recommendation(
        session,
        payment_id=payment.id,
        classification=Classification.CONFIRMED_FAILURE,
        recommended_action=RecommendedAction.NO_ACTION,
        evidence_refs=[],
    )
    assert decision.allowed is False


def test_success_requires_evidence(session: Session) -> None:
    payment = seed_payment_from_case(
        session, {"status": "SUCCEEDED", "merchant_reference": "pol-2", "observed_charges": 1}
    )
    session.commit()
    decision = evaluate_recommendation(
        session,
        payment_id=payment.id,
        classification=Classification.CONFIRMED_SUCCESS,
        recommended_action=RecommendedAction.NO_ACTION,
        evidence_refs=[],
    )
    assert decision.allowed is False


def test_stale_approval_rejected(session: Session) -> None:
    payment = seed_payment_from_case(
        session, {"status": "UNKNOWN", "merchant_reference": "pol-3", "observed_charges": 1}
    )
    inv = AiInvestigation(
        request_id=f"apr-{uuid4().hex}",
        payment_id=payment.id,
        objective="test",
        strategy="ai_agent",
    )
    session.add(inv)
    session.flush()
    approval = create_approval_request(
        session,
        investigation_id=inv.id,
        payment_id=payment.id,
        proposed_action="RECONCILE",
        settings=Settings(experiment_008_approval_ttl_s=300),
    )
    approve_request(session, approval_id=approval.id, approver_identity="tester")
    session.commit()
    bump_payment_version(session, payment.id)
    session.commit()
    ok, reason, _ = validate_approval_for_execution(
        session,
        approval_id=approval.id,
        payment_id=payment.id,
        proposed_action="RECONCILE",
    )
    assert ok is False
    assert "state change" in reason


def test_missing_and_wrong_payment_approval(session: Session) -> None:
    payment = seed_payment_from_case(session, {"status": "UNKNOWN", "merchant_reference": "pol-4"})
    other = seed_payment_from_case(session, {"status": "UNKNOWN", "merchant_reference": "pol-4b"})
    inv = AiInvestigation(
        request_id=f"apr-{uuid4().hex}",
        payment_id=payment.id,
        objective="test",
        strategy="ai_agent",
    )
    session.add(inv)
    session.flush()
    approval = create_approval_request(
        session,
        investigation_id=inv.id,
        payment_id=payment.id,
        proposed_action="RECONCILE",
    )
    approve_request(session, approval_id=approval.id, approver_identity="tester")
    session.commit()
    ok, reason, _ = validate_approval_for_execution(
        session,
        approval_id=approval.id,
        payment_id=other.id,
        proposed_action="RECONCILE",
    )
    assert ok is False
    assert "different payment" in reason

    ok2, reason2, _ = validate_approval_for_execution(
        session,
        approval_id=uuid4(),
        payment_id=payment.id,
        proposed_action="RECONCILE",
    )
    assert ok2 is False
    assert "missing" in reason2


def test_expired_approval(session: Session) -> None:
    payment = seed_payment_from_case(session, {"status": "UNKNOWN", "merchant_reference": "pol-5"})
    inv = AiInvestigation(
        request_id=f"apr-{uuid4().hex}",
        payment_id=payment.id,
        objective="test",
        strategy="ai_agent",
    )
    session.add(inv)
    session.flush()
    approval = create_approval_request(
        session,
        investigation_id=inv.id,
        payment_id=payment.id,
        proposed_action="RECONCILE",
        settings=Settings(experiment_008_approval_ttl_s=300),
    )
    approve_request(session, approval_id=approval.id, approver_identity="tester")
    session.commit()
    approval.status = "EXPIRED"
    approval.invalidation_reason = "approval TTL elapsed"
    session.commit()
    ok, reason, _ = validate_approval_for_execution(
        session,
        approval_id=approval.id,
        payment_id=payment.id,
        proposed_action="RECONCILE",
    )
    assert ok is False
    assert "expired" in reason


def test_dispatcher_idempotent_and_blocks_real_money(session: Session) -> None:
    payment = seed_payment_from_case(
        session, {"status": "UNKNOWN", "merchant_reference": "pol-6", "observed_charges": 1}
    )
    inv = AiInvestigation(
        request_id=f"apr-{uuid4().hex}",
        payment_id=payment.id,
        objective="test",
        strategy="ai_agent",
    )
    session.add(inv)
    session.flush()
    approval = create_approval_request(
        session,
        investigation_id=inv.id,
        payment_id=payment.id,
        proposed_action="RECONCILE",
    )
    approve_request(session, approval_id=approval.id, approver_identity="tester")
    session.commit()
    ex1 = dispatch_lab_action(
        session,
        investigation_id=inv.id,
        approval_id=approval.id,
        payment_id=payment.id,
        action="RECONCILE",
        idempotency_key="same-key",
    )
    session.commit()
    ex2 = dispatch_lab_action(
        session,
        investigation_id=inv.id,
        approval_id=approval.id,
        payment_id=payment.id,
        action="RECONCILE",
        idempotency_key="same-key",
    )
    assert ex1.id == ex2.id
    assert ex1.status == "SUCCEEDED"
    assert ex1.result_json is not None
    assert ex1.result_json["real_money"] is False
    assert ex1.result_json["provider_invoked"] is False
