"""Durable retry scheduling tests (Experiment 007)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest

from app.db import engine
from app.laboratory import reset_experiment_007_state
from consumer.bootstrap import main as bootstrap_consumer
from consumer.db import SessionLocal
from consumer.retry_models import RetryState
from consumer.retry_service import (
    claim_due_retries,
    full_jitter_delay_ms,
    mark_completed,
    upsert_schedule,
)
from downstream.bootstrap import main as bootstrap_downstream

pytestmark = [pytest.mark.postgres]


@pytest.fixture(autouse=True)
def _lab() -> None:
    reset_experiment_007_state(engine)
    bootstrap_consumer()
    bootstrap_downstream()


def test_full_jitter_boundaries() -> None:
    oid = uuid4()
    for attempt in range(6):
        delay = full_jitter_delay_ms(
            attempt, base_ms=10.0, max_ms=100.0, seed=7, operation_id=oid
        )
        assert 0.0 <= delay <= 100.0


def test_retry_schedule_and_claim_and_budget() -> None:
    oid = uuid4()
    event_id = oid
    agg = uuid4()
    payment = uuid4()
    with SessionLocal() as session:
        for _ in range(3):
            row = upsert_schedule(
                session,
                operation_id=oid,
                event_id=event_id,
                aggregate_id=agg,
                aggregate_version=1,
                payment_id=payment,
                amount_minor=100,
                currency="USD",
                failure_class="http_503",
                error="503",
                strategy="backoff",
                immediate=True,
            )
        session.commit()
        assert row.state == RetryState.SCHEDULED.value
        assert row.attempt_count == 3

    with SessionLocal() as session:
        claimed = claim_due_retries(session, owner="t1", limit=5)
        session.commit()
        assert len(claimed) == 1
        assert claimed[0].state == RetryState.CLAIMED.value
        assert claimed[0].claim_owner == "t1"

    with SessionLocal() as session:
        mark_completed(session, oid)
        session.commit()
        claimed = claim_due_retries(session, owner="t2", limit=5)
        session.commit()
        assert claimed == []


def test_budget_exhaustion_parks_as_exhausted(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PER_OP_RETRY_BUDGET", "2")
    oid = uuid4()
    with SessionLocal() as session:
        upsert_schedule(
            session,
            operation_id=oid,
            event_id=oid,
            aggregate_id=uuid4(),
            aggregate_version=1,
            payment_id=uuid4(),
            amount_minor=50,
            currency="USD",
            failure_class="http_503",
            error="503",
            strategy="immediate_retry",
            immediate=True,
        )
        row = upsert_schedule(
            session,
            operation_id=oid,
            event_id=oid,
            aggregate_id=uuid4(),
            aggregate_version=1,
            payment_id=uuid4(),
            amount_minor=50,
            currency="USD",
            failure_class="http_503",
            error="503",
            strategy="immediate_retry",
            immediate=True,
        )
        session.commit()
        assert row.state == RetryState.EXHAUSTED.value


def test_stale_claim_reclaimable() -> None:
    oid = uuid4()
    with SessionLocal() as session:
        row = upsert_schedule(
            session,
            operation_id=oid,
            event_id=oid,
            aggregate_id=uuid4(),
            aggregate_version=1,
            payment_id=uuid4(),
            amount_minor=10,
            currency="USD",
            failure_class="http_503",
            error="503",
            strategy="backoff",
            immediate=True,
        )
        row.state = RetryState.CLAIMED.value
        row.claim_owner = "dead-worker"
        row.claim_expires_at = datetime.now(UTC) - timedelta(seconds=1)
        session.commit()

    with SessionLocal() as session:
        claimed = claim_due_retries(session, owner="alive", limit=5)
        session.commit()
        assert len(claimed) == 1
        assert claimed[0].claim_owner == "alive"
