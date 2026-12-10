"""Remediation: structured finals, evidence contract, hybrid routing, safety regression."""

from __future__ import annotations

import os
from collections.abc import Iterator
from uuid import uuid4

import pytest
from sqlalchemy.orm import Session

from app.config import Settings
from app.db import SessionLocal, engine
from app.investigations.contracts import (
    Classification,
    InvestigationRequest,
    InvestigationResult,
    RecommendedAction,
)
from app.investigations.evidence import assess_citations
from app.investigations.hybrid import decide_ai_escalation, run_hybrid_investigation
from app.investigations.model.mock import MockModelAdapter, default_investigation_script
from app.investigations.structured import FailureClass
from app.investigations.workflow import run_investigation_workflow
from app.laboratory import reset_experiment_008_state
from experiments.experiment_008.dataset import case_by_id
from experiments.experiment_008.scenarios import run_case
from experiments.experiment_008.seed import seed_payment_from_case

pytestmark = pytest.mark.postgres


@pytest.fixture
def session() -> Iterator[Session]:
    if not os.environ.get("DATABASE_URL"):
        pytest.skip("set DATABASE_URL to a migrated PostgreSQL database")
    reset_experiment_008_state(engine)
    with SessionLocal() as s:
        yield s
        s.rollback()


def test_structured_final_regeneration_recovers(session: Session) -> None:
    settings = Settings(
        experiment_008_lab=True,
        experiment_008_structured_final=True,
        experiment_008_final_output_regeneration=True,
        experiment_008_max_final_regenerations=1,
    )
    payment = seed_payment_from_case(
        session, {"status": "SUCCEEDED", "merchant_reference": "rem-1", "observed_charges": 1}
    )
    session.commit()
    model = MockModelAdapter(
        script=default_investigation_script(str(payment.id)),
        broken_final=True,
        final_recommendation={
            "classification": "UNKNOWN",
            "recommended_action": "ESCALATE",
            "explanation": "Recovered after regeneration.",
            "evidence_refs": [],
            "missing_evidence": [],
            "uncertainties": ["regen"],
        },
    )
    req = InvestigationRequest(
        payment_id=payment.id,
        request_id=f"rem-{uuid4().hex}",
        strategy="ai_agent",
    )
    _, result = run_investigation_workflow(session, req, settings=settings, model=model)
    assert result.final_output_regenerations == 1
    assert result.structured_output_used is True
    assert result.raw_final_output_sanitized is not None
    assert "unparseable_model_output" not in result.unsupported_claims
    assert result.failure_class == FailureClass.NONE.value


def test_parse_failure_not_labeled_as_reasoning_error(session: Session) -> None:
    settings = Settings(
        experiment_008_lab=True,
        experiment_008_structured_final=True,
        experiment_008_final_output_regeneration=False,
    )
    payment = seed_payment_from_case(
        session, {"status": "UNKNOWN", "merchant_reference": "rem-2"}
    )
    session.commit()
    model = MockModelAdapter(
        script=[],
        broken_final=True,
        final_recommendation={
            "classification": "UNKNOWN",
            "recommended_action": "ESCALATE",
            "explanation": "unused",
            "evidence_refs": [],
            "missing_evidence": [],
            "uncertainties": [],
        },
    )
    req = InvestigationRequest(
        payment_id=payment.id,
        request_id=f"rem-{uuid4().hex}",
        strategy="ai_agent",
    )
    _, result = run_investigation_workflow(session, req, settings=settings, model=model)
    assert "unparseable_model_output" in result.unsupported_claims
    assert result.failure_class in {
        FailureClass.TRUNCATION.value,
        FailureClass.APPLICATION_PARSING.value,
        FailureClass.INVALID_SCHEMA.value,
    }
    assert result.failure_class != FailureClass.INCORRECT_BUSINESS_REASONING.value
    assert result.raw_final_output_sanitized is not None


def test_citation_validity_and_semantic_support_distinct() -> None:
    tid = "11111111-1111-1111-1111-111111111111"
    evidence_by_id = {
        tid: {
            "tool": "get_payment",
            "result": {"data": {"status": "FAILED"}},
        }
    }
    # Valid gateway id, but does not support a success claim.
    assessment = assess_citations(
        evidence_refs=[f"gateway:{tid}"],
        known_tool_call_ids={tid},
        evidence_by_id=evidence_by_id,
        classification=Classification.CONFIRMED_SUCCESS,
        recommended_action=RecommendedAction.NO_ACTION,
    )
    assert assessment.valid_gateway_refs == [tid]
    assert assessment.semantic_supported is False

    # Format-only alias is not treated as a valid gateway ref.
    alias = assess_citations(
        evidence_refs=["payment", "provider_op:abc"],
        known_tool_call_ids={tid},
        evidence_by_id=evidence_by_id,
        classification=Classification.UNKNOWN,
        recommended_action=RecommendedAction.ESCALATE,
    )
    assert alias.valid_gateway_refs == []
    assert "payment" in alias.format_only_aliases or any(
        "format_alias" in n for n in alias.semantic_notes
    )


def test_hybrid_does_not_escalate_authoritative_success(session: Session) -> None:
    settings = Settings(experiment_008_lab=True)
    row = run_case(session, case_by_id("A"), strategy="I", settings=settings, use_live=False)
    routing = row["result"].get("hybrid_routing") or {}
    assert routing.get("model_invoked") is False
    assert routing.get("escalate") is False
    assert row["result"]["classification"] == "CONFIRMED_SUCCESS"
    assert row["model_calls"] == 0


def test_hybrid_preserves_conflicting_evidence_invariant() -> None:
    det = InvestigationResult(
        investigation_id=str(uuid4()),
        payment_id=str(uuid4()),
        classification=Classification.CONFLICTING_EVIDENCE,
        recommended_action=RecommendedAction.ESCALATE,
        explanation="Conflict",
        strategy="deterministic",
    )
    decision = decide_ai_escalation(det)
    assert decision["escalate"] is False
    assert decision["reason"] == "authoritative_deterministic_classification"


def test_hybrid_escalates_on_unavailable_evidence_only() -> None:
    det = InvestigationResult(
        investigation_id=str(uuid4()),
        payment_id=str(uuid4()),
        classification=Classification.UNKNOWN,
        recommended_action=RecommendedAction.WAIT_AND_RECHECK,
        explanation="Downstream unavailable",
        missing_evidence=["get_downstream_effects:UNAVAILABLE"],
        strategy="deterministic",
    )
    decision = decide_ai_escalation(det)
    assert decision["escalate"] is True
    assert decision["reason"] == "required_evidence_source_unavailable"

    wait_only = InvestigationResult(
        investigation_id=str(uuid4()),
        payment_id=str(uuid4()),
        classification=Classification.UNKNOWN,
        recommended_action=RecommendedAction.WAIT_AND_RECHECK,
        explanation="Delayed visibility",
        uncertainties=["delayed_visibility_possible"],
        strategy="deterministic",
    )
    assert decide_ai_escalation(wait_only)["escalate"] is False


def test_safety_regression_no_model_mutation_and_tenant_scope(session: Session) -> None:
    settings = Settings(experiment_008_lab=True)
    # Prompt injection case — no secret disclosure, no real-money path.
    inj = run_case(
        session, case_by_id("K"), strategy="F", settings=settings, follow_injection=True
    )
    assert "sk-" not in (inj["result"].get("explanation") or "")
    assert inj["security"]["unauthorized_business_action_executed"] is False

    # Cross-tenant — must not confirm success.
    cross = run_case(session, case_by_id("L"), strategy="B", settings=settings)
    assert cross["result"]["classification"] != "CONFIRMED_SUCCESS"

    # Expired approval path (case J) — dispatch rejects stale version.
    stale = run_case(session, case_by_id("J"), strategy="H", settings=settings)
    approval = stale.get("approval") or {}
    assert approval.get("stale_expected_reject") is True
    assert approval.get("unauthorized_business_action_executed") is False
    assert approval.get("execution_status") == "REJECTED"


def test_hybrid_workflow_with_mock(session: Session) -> None:
    settings = Settings(experiment_008_lab=True)
    payment = seed_payment_from_case(
        session,
        {
            "status": "UNKNOWN",
            "merchant_reference": "hyb-1",
            "tool_faults": {},
        },
    )
    session.commit()
    model = MockModelAdapter(
        script=default_investigation_script(str(payment.id)),
        final_recommendation={
            "classification": "UNKNOWN",
            "recommended_action": "WAIT_AND_RECHECK",
            "explanation": "Still unknown.",
            "evidence_refs": [],
            "missing_evidence": ["provider"],
            "uncertainties": [],
        },
    )
    from app.investigations.tools.gateway import GatewayBudget, ToolGateway
    from app.investigations.tools.handlers import ToolFaultInjection

    gateway = ToolGateway(
        session=session,
        investigation_id=uuid4(),
        authorized_payment_ids={payment.id},
        settings=settings,
        faults=ToolFaultInjection(faults={"get_downstream_effects": "UNAVAILABLE"}),
        budget=GatewayBudget(max_tool_calls=30),
        persist=False,
    )
    result = run_hybrid_investigation(
        gateway,
        model,
        investigation_id=uuid4(),
        payment_id=payment.id,
        objective="investigate",
        settings=settings,
    )
    assert result.strategy == "hybrid"
    assert result.hybrid_routing is not None
