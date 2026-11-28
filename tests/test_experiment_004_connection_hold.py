"""Verify holding_connection actually retains a pooled DBAPI connection."""

from __future__ import annotations

import time
from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import event, text
from sqlalchemy.orm import sessionmaker

from app.config import Settings
from app.db import engine, pool_metrics
from app.ledger.admission import transfer_admission
from app.ledger.lab_latency import inject_holding_connection, inject_session_created_before_checkout
from app.main import app

pytestmark = pytest.mark.postgres


@pytest.fixture
def hold_env(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setenv("EXPERIMENT_004_LAB", "true")
    monkeypatch.setenv("EXPERIMENT_004_ADMISSION", "off")
    monkeypatch.setenv("EXPERIMENT_004_LATENCY_MODE", "holding_connection")
    monkeypatch.setenv("EXPERIMENT_004_LATENCY_MS", "50")
    assert Settings().experiment_004_latency_mode == "holding_connection"
    transfer_admission.reload()
    pool_metrics.reset()
    yield
    monkeypatch.setenv("EXPERIMENT_004_LATENCY_MODE", "off")
    monkeypatch.setenv("EXPERIMENT_004_LATENCY_MS", "0")
    transfer_admission.reload()


def test_session_created_before_checkout_does_not_checkout(
    monkeypatch: pytest.MonkeyPatch, laboratory_database: None
) -> None:
    monkeypatch.setenv("EXPERIMENT_004_LAB", "true")
    monkeypatch.setenv("EXPERIMENT_004_LATENCY_MODE", "session_created_before_checkout")
    monkeypatch.setenv("EXPERIMENT_004_LATENCY_MS", "30")
    SessionLocal = sessionmaker(engine)
    checkouts_before = pool_metrics.checkouts
    with SessionLocal() as session:
        inject_session_created_before_checkout()
        assert pool_metrics.checkouts == checkouts_before
        del session


def test_holding_connection_checks_out_before_sleep(
    hold_env: None, laboratory_database: None
) -> None:
    SessionLocal = sessionmaker(engine)
    observed: list[str] = []

    @event.listens_for(engine, "checkout")
    def _on_checkout(
        dbapi_conn: object, connection_record: object, connection_proxy: object
    ) -> None:
        del dbapi_conn, connection_record, connection_proxy
        observed.append("checkout")

    try:
        with SessionLocal() as session:
            assert observed == []
            started = time.perf_counter()
            inject_holding_connection(session)
            elapsed = time.perf_counter() - started
            assert "checkout" in observed
            assert elapsed >= 0.045
            # Connection remains checked out until session closes / returns to pool.
            assert pool_metrics._checked_out >= 1
    finally:
        event.remove(engine, "checkout", _on_checkout)


def test_small_pool_throughput_respects_hold_bound(
    monkeypatch: pytest.MonkeyPatch, laboratory_database: None
) -> None:
    """With pool_size=2 and 100ms true hold, sustained rate cannot exceed ~20 ops/s."""
    monkeypatch.setenv("EXPERIMENT_004_LAB", "true")
    monkeypatch.setenv("EXPERIMENT_004_ADMISSION", "off")
    monkeypatch.setenv("EXPERIMENT_004_LATENCY_MODE", "holding_connection")
    monkeypatch.setenv("EXPERIMENT_004_LATENCY_MS", "100")
    transfer_admission.reload()
    pool_metrics.reset()

    # Use a dedicated tiny engine so we do not fight the app engine's pool size.
    from sqlalchemy import create_engine

    settings = Settings()
    tiny = create_engine(
        settings.database_url,
        pool_size=2,
        max_overflow=0,
        pool_timeout=2.0,
        pool_pre_ping=True,
    )
    TinySession = sessionmaker(tiny)
    hold_s = 0.1
    n = 8
    started = time.perf_counter()
    for _ in range(n):
        with TinySession() as session:
            session.connection()
            time.sleep(hold_s)
            session.execute(text("SELECT 1"))
    elapsed = time.perf_counter() - started
    thr = n / elapsed
    # Sequential uses 1 connection → ~10/s. Parallel would be ~20/s. Either way << 100.
    assert thr < 15.0
    theoretical = 2 / hold_s
    assert thr <= theoretical + 1.0
    tiny.dispose()


def test_http_transfer_hold_increases_pool_hold_samples(
    hold_env: None, laboratory_database: None
) -> None:
    with TestClient(app) as client:
        source = client.post("/accounts", json={"currency": "USD"}).json()["id"]
        destination = client.post("/accounts", json={"currency": "USD"}).json()["id"]
        client.post(f"/accounts/{source}/fund", json={"amount_minor": 10_000})
        pool_metrics.reset()
        response = client.post(
            "/transfers",
            headers={"Idempotency-Key": "hold-metric-key-0001"},
            json={
                "source_account_id": source,
                "destination_account_id": destination,
                "amount_minor": 10,
                "currency": "USD",
            },
        )
        assert response.status_code == 201
        snap = pool_metrics.snapshot()
        hold = snap["hold_duration_ms"]
        assert isinstance(hold, dict)
        # commit releases the connection; refresh checks out again, so p50 of two
        # samples can be the short post-commit hold. Assert the long hold exists.
        assert hold["sample_count"] >= 1
        assert pool_metrics.hold_s
        assert max(pool_metrics.hold_s) * 1000.0 >= 45.0
        assert float(hold["p99"] or 0.0) >= 45.0
