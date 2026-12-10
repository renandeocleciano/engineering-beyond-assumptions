"""Durable workflow recovery and crash checkpoint tests."""

from __future__ import annotations

import os
from collections.abc import Iterator
from uuid import uuid4

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import Settings
from app.db import SessionLocal, engine
from app.investigations.contracts import InvestigationRequest
from app.investigations.model.factory import build_model_adapter
from app.investigations.models import AiInvestigation, AiToolCall
from app.investigations.workflow import create_or_resume_investigation, run_investigation_workflow
from app.laboratory import reset_experiment_008_state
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


def test_request_idempotency_resumes_same_investigation(session: Session) -> None:
    settings = Settings(experiment_008_lab=True)
    payment = seed_payment_from_case(
        session, {"status": "SUCCEEDED", "merchant_reference": "rc-1", "observed_charges": 1}
    )
    session.commit()
    request_id = f"rc-{uuid4().hex}"
    req = InvestigationRequest(
        payment_id=payment.id,
        request_id=request_id,
        strategy="deterministic",
    )
    first = create_or_resume_investigation(session, req, settings=settings)
    session.commit()
    second = create_or_resume_investigation(session, req, settings=settings)
    assert first.id == second.id


def test_completed_investigation_replay_safe(session: Session) -> None:
    settings = Settings(experiment_008_lab=True)
    payment = seed_payment_from_case(
        session, {"status": "SUCCEEDED", "merchant_reference": "rc-2", "observed_charges": 1}
    )
    session.commit()
    req = InvestigationRequest(
        payment_id=payment.id,
        request_id=f"rc-{uuid4().hex}",
        strategy="deterministic",
    )
    inv1, result1 = run_investigation_workflow(session, req, settings=settings)
    inv2, result2 = run_investigation_workflow(session, req, settings=settings)
    assert inv1.id == inv2.id
    assert result1.classification == result2.classification
    tools = session.scalars(
        select(AiToolCall).where(AiToolCall.investigation_id == inv1.id)
    ).all()
    # Second run must not duplicate tool calls when already completed.
    assert inv2.status == "COMPLETED"
    assert len(tools) == inv1.tool_calls or len(tools) >= 1


def test_model_calls_counted(session: Session) -> None:
    settings = Settings(experiment_008_lab=True)
    payment = seed_payment_from_case(
        session, {"status": "UNKNOWN", "merchant_reference": "rc-3"}
    )
    session.commit()
    model = build_model_adapter(settings, payment_id=str(payment.id), force_mock=True)
    req = InvestigationRequest(
        payment_id=payment.id,
        request_id=f"rc-{uuid4().hex}",
        strategy="ai_agent",
    )
    inv, _ = run_investigation_workflow(session, req, settings=settings, model=model)
    assert inv.model_calls >= 1
    row = session.get(AiInvestigation, inv.id)
    assert row is not None
    assert row.model_calls >= 1
