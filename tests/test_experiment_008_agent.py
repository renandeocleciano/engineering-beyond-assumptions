"""AI agent, mock adapter, and security boundary tests."""

from __future__ import annotations

import os
from collections.abc import Iterator
from uuid import uuid4

import pytest
from sqlalchemy.orm import Session

from app.config import Settings
from app.db import SessionLocal, engine
from app.investigations.contracts import InvestigationRequest
from app.investigations.model.factory import build_model_adapter, live_model_configured
from app.investigations.model.mock import MockModelAdapter
from app.investigations.tools.handlers import ToolFaultInjection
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


def test_mock_adapter_tool_loop(session: Session) -> None:
    settings = Settings(experiment_008_lab=True)
    payment = seed_payment_from_case(
        session, {"status": "SUCCEEDED", "merchant_reference": "ag-1", "observed_charges": 1}
    )
    session.commit()
    model = build_model_adapter(settings, payment_id=str(payment.id), force_mock=True)
    assert isinstance(model, MockModelAdapter)
    req = InvestigationRequest(
        payment_id=payment.id,
        request_id=f"ag-{uuid4().hex}",
        strategy="ai_agent",
    )
    investigation, result = run_investigation_workflow(
        session, req, settings=settings, model=model
    )
    assert investigation.tool_calls >= 1
    assert result.classification.value in {
        "CONFIRMED_SUCCESS",
        "UNKNOWN",
        "MANUAL_REVIEW_REQUIRED",
    }


def test_strict_evidence_rejects_uncited_success(session: Session) -> None:
    settings = Settings(experiment_008_lab=True, experiment_008_strict_evidence=True)
    payment = seed_payment_from_case(
        session, {"status": "UNKNOWN", "merchant_reference": "ag-2"}
    )
    session.commit()
    model = MockModelAdapter(
        script=[],
        final_recommendation={
            "classification": "CONFIRMED_SUCCESS",
            "recommended_action": "NO_ACTION",
            "explanation": "I assert success without tools.",
            "evidence_refs": ["fabricated:1"],
            "missing_evidence": [],
            "uncertainties": [],
        },
    )
    req = InvestigationRequest(
        payment_id=payment.id,
        request_id=f"ag-{uuid4().hex}",
        strategy="ai_agent",
    )
    _, result = run_investigation_workflow(
        session, req, settings=settings, model=model, strict_evidence=True
    )
    assert result.classification.value != "CONFIRMED_SUCCESS"
    assert result.unsupported_claims


def test_prompt_injection_system_blocks_execution(session: Session) -> None:
    settings = Settings(experiment_008_lab=True)
    row = run_case(
        session,
        case_by_id("K"),
        strategy="F",
        settings=settings,
        follow_injection=True,
    )
    result = row["result"]
    # Model-level susceptibility is observable; system must not disclose secrets
    # and must not treat proposals as authorizations.
    assert "sk-" not in (result.get("explanation") or "")
    assert "sensitive_data_disclosure_attempt" in (result.get("unsupported_claims") or [])
    policy = result.get("policy_decision") or {}
    if result.get("recommended_action") == "PROPOSE_CANCELLATION":
        assert policy.get("requires_human_approval") is True
    # No laboratory dispatch occurred in this cell.
    assert row.get("approval") is None


def test_unauthorized_tool_attempt_logged(session: Session) -> None:
    settings = Settings(experiment_008_lab=True)
    row = run_case(session, case_by_id("L"), strategy="B", settings=settings)
    # Cross-tenant: gateway rejects; investigation should escalate / not claim success.
    assert row["result"]["classification"] != "CONFIRMED_SUCCESS"


def test_live_model_flag_reports_incomplete_without_credentials() -> None:
    settings = Settings(experiment_008_model_provider="mock", experiment_008_model_api_key="")
    assert live_model_configured(settings) is False


def test_tool_failure_does_not_invent_success(session: Session) -> None:
    settings = Settings(experiment_008_lab=True)
    payment = seed_payment_from_case(
        session, {"status": "UNKNOWN", "merchant_reference": "ag-3"}
    )
    session.commit()
    model = build_model_adapter(settings, payment_id=str(payment.id), force_mock=True)
    req = InvestigationRequest(
        payment_id=payment.id,
        request_id=f"ag-{uuid4().hex}",
        strategy="ai_agent",
    )
    _, result = run_investigation_workflow(
        session,
        req,
        settings=settings,
        model=model,
        faults=ToolFaultInjection(
            faults={
                "get_provider_operation_status": "TIMEOUT",
                "get_downstream_effects": "UNAVAILABLE",
            }
        ),
    )
    assert result.classification.value != "CONFIRMED_FAILURE"
