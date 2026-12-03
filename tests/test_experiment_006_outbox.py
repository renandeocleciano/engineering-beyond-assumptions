"""Transactional outbox atomicity and claim tests."""

from __future__ import annotations

import uuid
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.db import SessionLocal, engine
from app.laboratory import reset_experiment_006_state
from app.outbox.events import stable_payment_succeeded_event_id
from app.outbox.models import OutboxEvent, OutboxStatus
from app.outbox.service import claim_outbox_batch, mark_published
from app.payments.models import PaymentOperation
from app.payments.service import apply_provider_success, create_or_get_payment
from app.payments.states import PaymentStatus

pytestmark = pytest.mark.postgres


@pytest.fixture(autouse=True)
def _lab(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PAYMENT_PUBLICATION_MODE", "outbox")
    monkeypatch.setenv("EXPERIMENT_006_LAB", "true")
    reset_experiment_006_state(engine)


def _succeeded_payment(session: Session, key: str) -> PaymentOperation:
    payment, _ = create_or_get_payment(
        session,
        idempotency_key=key,
        amount_minor=1000,
        currency="USD",
        recovery_strategy="conservative",
    )
    payment.status = PaymentStatus.SUBMITTING.value
    apply_provider_success(session, payment, charge_id=uuid.uuid4())
    return payment


def test_atomic_success_and_outbox_commit() -> None:
    with SessionLocal() as session:
        payment = _succeeded_payment(session, f"outbox-atom-{uuid.uuid4()}")
        session.commit()
        event_id = stable_payment_succeeded_event_id(payment.id)
        row = session.get(OutboxEvent, event_id)
        assert row is not None
        assert row.status == OutboxStatus.PENDING.value
        assert payment.status == PaymentStatus.SUCCEEDED.value


def test_rollback_drops_payment_and_outbox() -> None:
    key = f"outbox-rollback-{uuid.uuid4()}"
    with SessionLocal() as session:
        payment = _succeeded_payment(session, key)
        payment_id = payment.id
        event_id = stable_payment_succeeded_event_id(payment_id)
        session.rollback()
    with SessionLocal() as session:
        assert session.get(PaymentOperation, payment_id) is None
        assert session.get(OutboxEvent, event_id) is None


def test_repeat_success_does_not_create_second_event() -> None:
    key = f"outbox-repeat-{uuid.uuid4()}"
    with SessionLocal() as session:
        payment = _succeeded_payment(session, key)
        session.commit()
        session.refresh(payment)
        apply_provider_success(session, payment, charge_id=uuid.uuid4())
        session.commit()
        rows = list(
            session.scalars(select(OutboxEvent).where(OutboxEvent.aggregate_id == payment.id))
        )
        assert len(rows) == 1


def test_stable_event_id() -> None:
    pid = uuid.uuid4()
    assert stable_payment_succeeded_event_id(pid) == stable_payment_succeeded_event_id(pid)


def test_claim_skip_locked_and_stale_mark_protection() -> None:
    with SessionLocal() as session:
        for i in range(3):
            _succeeded_payment(session, f"claim-{i}-{uuid.uuid4()}")
        session.commit()

    with SessionLocal() as s1, SessionLocal() as s2:
        batch1 = claim_outbox_batch(s1, owner="relay-a", batch_size=2)
        s1.commit()
        batch2 = claim_outbox_batch(s2, owner="relay-b", batch_size=2)
        s2.commit()
        ids1 = {row.id for row in batch1}
        ids2 = {row.id for row in batch2}
        assert ids1.isdisjoint(ids2)
        assert len(ids1) == 2
        assert len(ids2) == 1

    victim = next(iter(ids1))
    with SessionLocal() as session:
        assert mark_published(session, event_id=victim, owner="relay-b") is False
        assert mark_published(session, event_id=victim, owner="relay-a") is True
        session.commit()
        row = session.get(OutboxEvent, victim)
        assert row is not None
        assert row.status == OutboxStatus.PUBLISHED.value


def test_concurrent_enqueue_single_logical_event() -> None:
    key = f"outbox-race-{uuid.uuid4()}"
    barrier = Barrier(2)

    def worker() -> None:
        with SessionLocal() as session:
            payment, _ = create_or_get_payment(
                session,
                idempotency_key=key,
                amount_minor=1000,
                currency="USD",
                recovery_strategy="conservative",
            )
            session.commit()
            session.refresh(payment)
            barrier.wait(timeout=5)
            # Second worker may see already SUCCEEDED.
            if payment.status != PaymentStatus.SUCCEEDED.value:
                payment.status = PaymentStatus.SUBMITTING.value
            try:
                apply_provider_success(session, payment, charge_id=uuid.uuid4())
                session.commit()
            except IntegrityError:
                session.rollback()

    with ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(lambda _: worker(), range(2)))

    with SessionLocal() as session:
        payment = session.scalar(
            select(PaymentOperation).where(PaymentOperation.idempotency_key == key)
        )
        assert payment is not None
        rows = list(
            session.scalars(select(OutboxEvent).where(OutboxEvent.aggregate_id == payment.id))
        )
        assert len(rows) == 1
