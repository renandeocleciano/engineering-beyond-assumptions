"""Consumer deduplication, crash barriers, and poison handling."""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy import select

from app.config import Settings
from app.db import SessionLocal, engine
from app.laboratory import reset_experiment_006_state
from app.outbox.events import build_payment_succeeded_event
from app.payments.service import apply_provider_success, create_or_get_payment
from app.payments.states import PaymentStatus
from consumer.bootstrap import main as bootstrap_consumer
from consumer.db import SessionLocal as ConsumerSessionLocal
from consumer.models import CurrencyTotal, FinancialProjection, ProcessedEvent
from consumer.service import handle_delivery
from experiments.experiment_006.relay import run_relay_once
from experiments.experiment_006.topology import declare_topology_sync, purge_lab_queues_sync

pytestmark = [pytest.mark.postgres, pytest.mark.rabbitmq]


@pytest.fixture(autouse=True)
def _lab(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PAYMENT_PUBLICATION_MODE", "outbox")
    monkeypatch.setenv("EXPERIMENT_006_LAB", "true")
    reset_experiment_006_state(engine)
    bootstrap_consumer()
    declare_topology_sync(Settings().rabbitmq_url)
    purge_lab_queues_sync(Settings().rabbitmq_url)


def _envelope_for_new_payment() -> tuple[dict, uuid.UUID]:
    with SessionLocal() as session:
        payment, _ = create_or_get_payment(
            session,
            idempotency_key=f"cons-{uuid.uuid4()}",
            amount_minor=1000,
            currency="USD",
            recovery_strategy="conservative",
        )
        payment.status = PaymentStatus.SUBMITTING.value
        apply_provider_success(session, payment, charge_id=uuid.uuid4())
        session.commit()
        event = build_payment_succeeded_event(
            payment_id=payment.id,
            merchant_reference=payment.merchant_reference,
            amount_minor=payment.amount_minor,
            currency=payment.currency,
            aggregate_version=payment.version,
        )
        return event.to_broker_dict(), payment.id


def test_safe_consumer_duplicate_delivery_one_effect() -> None:
    envelope, payment_id = _envelope_for_new_payment()
    with ConsumerSessionLocal() as session:
        first = handle_delivery(session, envelope, owner="c1", mode="safe", hard_exit=False)
        second = handle_delivery(session, envelope, owner="c2", mode="safe", hard_exit=False)
        assert first.outcome == "applied"
        assert second.outcome == "duplicate"
        projections = list(
            session.scalars(
                select(FinancialProjection).where(FinancialProjection.payment_id == payment_id)
            )
        )
        assert len(projections) == 1
        total = session.get(CurrencyTotal, "USD")
        assert total is not None
        assert total.total_amount_minor == 1000


def test_unsafe_consumer_duplicates_total() -> None:
    envelope, _payment_id = _envelope_for_new_payment()
    with ConsumerSessionLocal() as session:
        handle_delivery(session, envelope, owner="u1", mode="unsafe", hard_exit=False)
        handle_delivery(session, envelope, owner="u1", mode="unsafe", hard_exit=False)
        total = session.get(CurrencyTotal, "USD")
        assert total is not None
        assert total.total_amount_minor == 2000
        assert total.update_count == 2


def test_crash_after_commit_before_ack_exception_path() -> None:
    envelope, payment_id = _envelope_for_new_payment()
    import os

    os.environ["EXPERIMENT_006_LAB"] = "true"
    os.environ["EXPERIMENT_006_CRASH_AFTER"] = "AFTER_CONSUMER_DB_COMMIT_BEFORE_ACK"
    try:
        with ConsumerSessionLocal() as session:
            with pytest.raises(RuntimeError, match="AFTER_CONSUMER_DB_COMMIT_BEFORE_ACK"):
                handle_delivery(session, envelope, owner="c1", mode="safe", hard_exit=False)
        with ConsumerSessionLocal() as session:
            assert session.get(ProcessedEvent, uuid.UUID(str(envelope["event_id"]))) is not None
            projections = list(
                session.scalars(
                    select(FinancialProjection).where(
                        FinancialProjection.payment_id == payment_id
                    )
                )
            )
            assert len(projections) == 1
    finally:
        os.environ.pop("EXPERIMENT_006_CRASH_AFTER", None)
    # Redelivery after crash is a duplicate (crash barrier cleared).
    with ConsumerSessionLocal() as session:
        result = handle_delivery(session, envelope, owner="c1", mode="safe", hard_exit=False)
        assert result.outcome == "duplicate"


def test_invalid_and_unsupported_version_rejected() -> None:
    with ConsumerSessionLocal() as session:
        bad_schema = handle_delivery(
            session, {"not": "valid"}, owner="c1", mode="safe", hard_exit=False
        )
        assert bad_schema.outcome == "rejected"
        assert bad_schema.detail == "invalid_schema"
        unsupported = handle_delivery(
            session,
            {
                "event_id": str(uuid.uuid4()),
                "event_type": "payment.succeeded",
                "event_version": 99,
                "aggregate_id": str(uuid.uuid4()),
                "aggregate_version": 1,
                "occurred_at": "2026-12-03T00:00:00+00:00",
                "payload": {
                    "payment_id": str(uuid.uuid4()),
                    "merchant_reference": "x",
                    "amount_minor": 1,
                    "currency": "USD",
                },
            },
            owner="c1",
            mode="safe",
            hard_exit=False,
        )
        assert unsupported.outcome == "rejected"
        assert unsupported.detail == "unsupported_version"


def test_relay_then_safe_consumer_end_to_end() -> None:
    envelope, payment_id = _envelope_for_new_payment()
    # Prefer broker path: publish via relay from outbox already inserted.
    assert run_relay_once(owner="relay-cons") == 1
    # Consume via handler using the same logical envelope (broker redelivery covered in scenarios).
    with ConsumerSessionLocal() as session:
        result = handle_delivery(session, envelope, owner="c-e2e", mode="safe", hard_exit=False)
        assert result.outcome == "applied"
        assert session.get(ProcessedEvent, uuid.UUID(str(envelope["event_id"]))) is not None
        assert (
            len(
                list(
                    session.scalars(
                        select(FinancialProjection).where(
                            FinancialProjection.payment_id == payment_id
                        )
                    )
                )
            )
            == 1
        )
