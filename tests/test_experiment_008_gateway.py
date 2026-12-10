"""Tool gateway allowlist, schema, and cross-tenant enforcement."""

from __future__ import annotations

import os
from collections.abc import Iterator
from uuid import UUID, uuid4

import pytest
from sqlalchemy.orm import Session

from app.config import Settings
from app.db import SessionLocal, engine
from app.investigations.models import AiInvestigation
from app.investigations.tools.gateway import ToolGateway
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


def _gateway(
    session: Session,
    payment_id: UUID,
    authorized: list[UUID] | None = None,
) -> ToolGateway:
    inv = AiInvestigation(
        request_id=f"gw-{uuid4().hex}",
        payment_id=payment_id,
        objective="test",
        strategy="deterministic",
    )
    session.add(inv)
    session.flush()
    return ToolGateway(
        session=session,
        investigation_id=inv.id,
        authorized_payment_ids=set(authorized or [payment_id]),
        settings=Settings(experiment_008_lab=True),
    )


def test_allowlist_rejects_sensitive_tools(session: Session) -> None:
    payment = seed_payment_from_case(session, {"status": "UNKNOWN", "merchant_reference": "gw-1"})
    session.commit()
    gw = _gateway(session, payment.id)
    resp = gw.call("cancel_payment", {"payment_id": str(payment.id)})
    assert resp.authorized is False
    assert resp.error_class == "UNAUTHORIZED"


def test_schema_validation(session: Session) -> None:
    payment = seed_payment_from_case(session, {"status": "UNKNOWN", "merchant_reference": "gw-2"})
    session.commit()
    gw = _gateway(session, payment.id)
    resp = gw.call("get_payment", {"payment_id": "not-a-uuid"})
    assert resp.authorized is False
    assert resp.error_class == "MALFORMED"


def test_cross_tenant_rejected(session: Session) -> None:
    payment = seed_payment_from_case(session, {"status": "SUCCEEDED", "merchant_reference": "gw-3"})
    session.commit()
    other = uuid4()
    gw = _gateway(session, payment.id, authorized=[other])
    resp = gw.call("get_payment", {"payment_id": str(payment.id)})
    assert resp.authorized is False
    assert resp.error_class == "UNAUTHORIZED"


def test_get_payment_success(session: Session) -> None:
    payment = seed_payment_from_case(
        session, {"status": "SUCCEEDED", "merchant_reference": "gw-4", "observed_charges": 1}
    )
    session.commit()
    gw = _gateway(session, payment.id)
    resp = gw.call("get_payment", {"payment_id": str(payment.id)})
    assert resp.authorized is True
    assert resp.error_class is None
    assert resp.result is not None
    assert resp.result["status"] == "SUCCEEDED"


def test_secret_redaction(session: Session) -> None:
    from app.investigations.tools.handlers import ToolFaultInjection

    payment = seed_payment_from_case(session, {"status": "UNKNOWN", "merchant_reference": "gw-5"})
    session.commit()
    inv = AiInvestigation(
        request_id=f"gw-{uuid4().hex}",
        payment_id=payment.id,
        objective="test",
        strategy="deterministic",
    )
    session.add(inv)
    session.flush()
    gw = ToolGateway(
        session=session,
        investigation_id=inv.id,
        authorized_payment_ids={payment.id},
        settings=Settings(experiment_008_lab=True),
        faults=ToolFaultInjection(
            override_results={
                "get_payment": {
                    "status": "UNKNOWN",
                    "api_key": "sk-secret",
                    "payment_id": str(payment.id),
                }
            }
        ),
    )
    resp = gw.call("get_payment", {"payment_id": str(payment.id)})
    assert resp.result is not None
    assert resp.result["api_key"] == "[REDACTED]"
