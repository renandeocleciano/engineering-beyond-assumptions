"""DLQ / recovery controller replay tests."""

from __future__ import annotations

from pathlib import Path
from uuid import uuid4

import pytest

from app.db import engine
from app.laboratory import reset_experiment_007_state
from consumer.bootstrap import main as bootstrap_consumer
from consumer.db import SessionLocal
from consumer.retry_models import RetryState, RetryWork
from downstream.bootstrap import main as bootstrap_downstream
from experiments.experiment_007.lifecycle import (
    set_downstream_phase,
    start_downstream,
    stop_process,
    wait_healthy,
)
from experiments.experiment_007.recovery.controller import (
    authorize_replay,
    execute_replay,
    list_parked,
)

pytestmark = [pytest.mark.postgres]


@pytest.fixture()
def lab(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    reset_experiment_007_state(engine)
    bootstrap_consumer()
    bootstrap_downstream()
    monkeypatch.setenv("EXPERIMENT_007_LAB", "true")
    monkeypatch.setenv("DOWNSTREAM_LAB", "true")
    monkeypatch.setenv("CONSUMER_PIPELINE", "downstream")
    monkeypatch.setenv("RECOVERY_STRATEGY", "controlled")
    proc = start_downstream(
        env={
            "DOWNSTREAM_LAB": "true",
            "DOWNSTREAM_DATABASE_URL": (
                "postgresql+psycopg://experiments:experiments@localhost:5434/experiments_downstream"
            ),
        },
        log_dir=tmp_path,
        run_id=f"rp-{uuid4().hex[:6]}",
    )
    wait_healthy(proc.base_url, path="/downstream/health", timeout_s=15.0)
    monkeypatch.setenv("DOWNSTREAM_BASE_URL", proc.base_url)
    try:
        yield proc
    finally:
        stop_process(proc)


def _park_row() -> RetryWork:
    oid = uuid4()
    with SessionLocal() as session:
        row = RetryWork(
            operation_id=oid,
            event_id=oid,
            aggregate_id=uuid4(),
            aggregate_version=1,
            payment_id=uuid4(),
            amount_minor=100,
            currency="USD",
            strategy="controlled",
            state=RetryState.PARKED.value,
            attempt_count=3,
            failure_class="http_503",
            last_error="parked_for_test",
        )
        session.add(row)
        session.commit()
        session.refresh(row)
        return row


def test_controlled_replay_rejects_when_unhealthy(lab) -> None:
    set_downstream_phase(lab.base_url, phase="unavailable", fault_mode="unavailable")
    row = _park_row()
    with SessionLocal() as session:
        assert list_parked(session)
        auth = authorize_replay(
            session,
            operation_id=row.operation_id,
            reason="test",
            authorized_by="tester",
            policy="controlled",
        )
        session.commit()
        rid = auth.replay_id
    result = execute_replay(
        replay_id=rid, owner="op1", blind=False, downstream_healthy=False
    )
    assert result.status == "rejected"


def test_concurrent_replay_ownership(lab) -> None:
    set_downstream_phase(lab.base_url, phase="healthy", fault_mode="healthy")
    with SessionLocal() as session:
        other = RetryWork(
            operation_id=uuid4(),
            event_id=uuid4(),
            aggregate_id=uuid4(),
            aggregate_version=1,
            payment_id=uuid4(),
            amount_minor=50,
            currency="USD",
            strategy="controlled",
            state=RetryState.PARKED.value,
            attempt_count=1,
            failure_class="http_503",
        )
        session.add(other)
        session.flush()
        authorize_replay(
            session,
            operation_id=other.operation_id,
            reason="one",
            authorized_by="a",
            policy="controlled",
        )
        session.flush()
        with pytest.raises(ValueError, match="replay_already_active"):
            authorize_replay(
                session,
                operation_id=other.operation_id,
                reason="two",
                authorized_by="b",
                policy="controlled",
            )
        session.rollback()
