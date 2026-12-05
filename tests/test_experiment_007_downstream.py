"""Downstream Financial Operations Service tests."""

from __future__ import annotations

from pathlib import Path
from uuid import uuid4

import httpx
import pytest

from app.db import engine
from app.laboratory import reset_experiment_007_state
from downstream.bootstrap import main as bootstrap_downstream
from experiments.experiment_007.lifecycle import (
    fetch_downstream_metrics,
    reset_downstream_metrics,
    set_downstream_phase,
    start_downstream,
    stop_process,
    wait_healthy,
)

pytestmark = [pytest.mark.postgres]


@pytest.fixture()
def downstream_svc(tmp_path: Path):
    reset_experiment_007_state(engine)
    bootstrap_downstream()
    proc = start_downstream(
        env={
            "DOWNSTREAM_LAB": "true",
            "DOWNSTREAM_DATABASE_URL": (
                "postgresql+psycopg://experiments:experiments@localhost:5434/experiments_downstream"
            ),
        },
        log_dir=tmp_path,
        run_id=f"ds-{uuid4().hex[:6]}",
    )
    wait_healthy(proc.base_url, path="/downstream/health", timeout_s=15.0)
    reset_downstream_metrics(proc.base_url)
    try:
        yield proc
    finally:
        stop_process(proc)


def test_stable_operation_identity_and_conflict(downstream_svc) -> None:
    base = downstream_svc.base_url
    set_downstream_phase(base, phase="healthy", fault_mode="healthy")
    op_id = str(uuid4())
    payment_id = str(uuid4())
    event_id = str(uuid4())
    payload = {
        "operation_id": op_id,
        "payment_id": payment_id,
        "source_event_id": event_id,
        "amount_minor": 1000,
        "currency": "USD",
    }
    with httpx.Client(timeout=2.0) as client:
        first = client.post(f"{base}/downstream/operations", json=payload)
        assert first.status_code == 201
        second = client.post(f"{base}/downstream/operations", json=payload)
        assert second.status_code in {200, 201}
        conflict = client.post(
            f"{base}/downstream/operations",
            json={**payload, "amount_minor": 999},
        )
        assert conflict.status_code == 409
    metrics = fetch_downstream_metrics(base)
    assert metrics["committed_effects"] == 1
    assert metrics["duplicate_idempotent"] >= 1
    assert metrics["conflict_responses"] >= 1


def test_unavailable_and_capacity(downstream_svc) -> None:
    base = downstream_svc.base_url
    set_downstream_phase(base, phase="unavailable", fault_mode="unavailable")
    payload = {
        "operation_id": str(uuid4()),
        "payment_id": str(uuid4()),
        "source_event_id": str(uuid4()),
        "amount_minor": 100,
        "currency": "USD",
    }
    with httpx.Client(timeout=2.0) as client:
        response = client.post(f"{base}/downstream/operations", json=payload)
        assert response.status_code == 503
    metrics = fetch_downstream_metrics(base)
    assert metrics["http_503"] >= 1


def test_commit_then_timeout_effect_persists(downstream_svc) -> None:
    base = downstream_svc.base_url
    set_downstream_phase(
        base,
        phase="healthy",
        fault_mode="commit_then_timeout",
        latency_ms=0,
    )
    # Force commit-then-timeout delay via env on running process through lab phase.
    set_downstream_phase(base, phase="healthy", fault_mode="commit_then_timeout")
    op_id = str(uuid4())
    payload = {
        "operation_id": op_id,
        "payment_id": str(uuid4()),
        "source_event_id": str(uuid4()),
        "amount_minor": 250,
        "currency": "USD",
    }
    with httpx.Client(timeout=2.0) as client:
        # Response may be slow but should eventually return; effect must exist.
        response = client.post(f"{base}/downstream/operations", json=payload)
        assert response.status_code == 201
        lookup = client.get(f"{base}/downstream/operations/{op_id}")
        assert lookup.status_code == 200
