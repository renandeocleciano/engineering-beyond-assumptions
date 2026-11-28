"""HTTP and unit tests for Experiment 004 admission control."""

from __future__ import annotations

from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.ledger.admission import TransferAdmission, transfer_admission
from app.main import app

pytestmark = pytest.mark.postgres


@pytest.fixture
def lab_env(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setenv("EXPERIMENT_004_LAB", "true")
    monkeypatch.setenv("EXPERIMENT_004_ADMISSION", "bounded")
    monkeypatch.setenv("EXPERIMENT_004_MAX_INFLIGHT", "1")
    monkeypatch.setenv("EXPERIMENT_004_LATENCY_MODE", "off")
    monkeypatch.setenv("EXPERIMENT_004_LATENCY_MS", "0")
    assert Settings().experiment_004_lab is True
    transfer_admission.reload()
    yield
    monkeypatch.delenv("EXPERIMENT_004_LAB", raising=False)
    monkeypatch.setenv("EXPERIMENT_004_ADMISSION", "off")
    transfer_admission.reload()


def test_lab_metrics_hidden_when_disabled(
    monkeypatch: pytest.MonkeyPatch, client: TestClient
) -> None:
    monkeypatch.setenv("EXPERIMENT_004_LAB", "false")
    transfer_admission.reload()
    assert client.get("/lab/experiment-004/metrics").status_code == 404



def test_bounded_semaphore_rejects_second_permit(lab_env: None) -> None:
    gate = TransferAdmission()
    with gate.permit() as first:
        assert first is True
        with gate.permit() as second:
            assert second is False
    assert gate.stats.snapshot()["rejected"] == 1


def test_bounded_admission_http_503_while_busy(
    lab_env: None, laboratory_database: None
) -> None:
    with TestClient(app) as client:
        source = client.post("/accounts", json={"currency": "USD"}).json()["id"]
        destination = client.post("/accounts", json={"currency": "USD"}).json()["id"]
        client.post(f"/accounts/{source}/fund", json={"amount_minor": 10_000})
        with transfer_admission.permit() as held:
            assert held is True
            response = client.post(
                "/transfers",
                headers={"Idempotency-Key": "busy-reject-0001"},
                json={
                    "source_account_id": source,
                    "destination_account_id": destination,
                    "amount_minor": 10,
                    "currency": "USD",
                },
            )
        assert response.status_code == 503
        assert response.headers.get("retry-after") == "1"
        metrics = client.get("/lab/experiment-004/metrics")
        assert metrics.status_code == 200
        assert metrics.json()["admission"]["rejected"] >= 1


def test_same_key_reuse_under_lab_mode(lab_env: None, laboratory_database: None) -> None:
    with TestClient(app) as client:
        source = client.post("/accounts", json={"currency": "USD"}).json()["id"]
        destination = client.post("/accounts", json={"currency": "USD"}).json()["id"]
        client.post(f"/accounts/{source}/fund", json={"amount_minor": 10_000})
        payload = {
            "source_account_id": source,
            "destination_account_id": destination,
            "amount_minor": 25,
            "currency": "USD",
        }
        headers = {"Idempotency-Key": "lab-idem-key-0001"}
        first = client.post("/transfers", headers=headers, json=payload)
        second = client.post("/transfers", headers=headers, json=payload)
        assert first.status_code == 201
        assert second.status_code == 200
        assert first.json()["id"] == second.json()["id"]
