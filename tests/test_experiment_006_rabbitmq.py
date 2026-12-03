"""RabbitMQ topology, publisher confirms, and relay integration."""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy import select

from app.config import Settings
from app.db import SessionLocal, engine
from app.laboratory import reset_experiment_006_state
from app.outbox.events import stable_payment_succeeded_event_id
from app.outbox.models import OutboxEvent, OutboxPublishAttempt, OutboxStatus
from app.outbox.publisher import OutboxPublisher, publish_sync
from app.payments.service import apply_provider_success, create_or_get_payment
from app.payments.states import PaymentStatus
from experiments.experiment_006.relay import run_relay_once
from experiments.experiment_006.topology import (
    declare_topology_sync,
    purge_lab_queues_sync,
    queue_message_count_sync,
)

pytestmark = [pytest.mark.postgres, pytest.mark.rabbitmq]


@pytest.fixture(autouse=True)
def _lab(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PAYMENT_PUBLICATION_MODE", "outbox")
    monkeypatch.setenv("EXPERIMENT_006_LAB", "true")
    reset_experiment_006_state(engine)
    settings = Settings()
    declare_topology_sync(settings.rabbitmq_url)
    purge_lab_queues_sync(settings.rabbitmq_url)


def test_topology_durable_queue() -> None:
    topo = declare_topology_sync(Settings().rabbitmq_url)
    assert topo["durable"] is True
    assert topo["publisher_confirms"] is True
    assert topo["queue_type"] == "classic"


def test_publisher_confirm_and_queue_depth() -> None:
    event_id = uuid.uuid4()
    envelope = {
        "event_id": str(event_id),
        "event_type": "payment.succeeded",
        "event_version": 1,
        "aggregate_id": str(uuid.uuid4()),
        "aggregate_version": 1,
        "occurred_at": "2026-12-03T00:00:00+00:00",
        "payload": {
            "payment_id": str(uuid.uuid4()),
            "merchant_reference": "mr",
            "amount_minor": 10,
            "currency": "USD",
        },
    }
    result = publish_sync(envelope, event_id=event_id)
    assert result.confirmed is True
    assert result.routed is True
    assert queue_message_count_sync(Settings().rabbitmq_url) >= 1


def test_unroutable_publish_detected() -> None:
    import asyncio

    async def _run() -> None:
        publisher = OutboxPublisher(routing_key="payment.no.such.route")
        await publisher.connect()
        try:
            result = await publisher.publish(
                {
                    "event_id": str(uuid.uuid4()),
                    "event_type": "payment.succeeded",
                    "event_version": 1,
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
                event_id=uuid.uuid4(),
            )
            assert result.routed is False
            assert result.error is not None
            assert "unroutable" in result.error
        finally:
            await publisher.close()

    asyncio.run(_run())


def test_relay_publishes_and_marks_published() -> None:
    with SessionLocal() as session:
        payment, _ = create_or_get_payment(
            session,
            idempotency_key=f"relay-{uuid.uuid4()}",
            amount_minor=1000,
            currency="USD",
            recovery_strategy="conservative",
        )
        payment.status = PaymentStatus.SUBMITTING.value
        apply_provider_success(session, payment, charge_id=uuid.uuid4())
        session.commit()
        payment_id = payment.id

    count = run_relay_once(owner="test-relay")
    assert count == 1
    with SessionLocal() as session:
        row = session.get(OutboxEvent, stable_payment_succeeded_event_id(payment_id))
        assert row is not None
        assert row.status == OutboxStatus.PUBLISHED.value
        attempts = list(
            session.scalars(
                select(OutboxPublishAttempt).where(
                    OutboxPublishAttempt.outbox_event_id == row.id
                )
            )
        )
        assert attempts
        assert attempts[0].outcome == "confirmed"
    assert queue_message_count_sync(Settings().rabbitmq_url) >= 1
