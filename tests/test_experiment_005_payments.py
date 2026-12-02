"""Local payment operation tests (Transaction API DB + live provider HTTP)."""

from __future__ import annotations

import time
import uuid
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier

import pytest
from fastapi.testclient import TestClient

from app.db import SessionLocal, engine
from app.laboratory import require_laboratory_database_url, reset_experiment_005_state
from app.payments.reconciliation import reconcile_payment
from app.payments.service import execute_payment
from app.payments.states import PaymentStatus
from experiments.experiment_005.lifecycle import (
    ManagedProcess,
    choose_available_port,
    start_provider,
    stop_process,
    wait_healthy,
)
from provider.bootstrap import main as bootstrap_provider
from provider.settings import ProviderSettings

pytestmark = pytest.mark.postgres


@pytest.fixture
def provider_http(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[ManagedProcess]:
    settings = ProviderSettings()
    require_laboratory_database_url()
    require_laboratory_database_url(settings.provider_database_url)
    bootstrap_provider()
    reset_experiment_005_state(engine)
    port = choose_available_port(8021)
    monkeypatch.setenv("PROVIDER_LAB", "true")
    monkeypatch.setenv("EXPERIMENT_005_LAB", "true")
    monkeypatch.setenv("PROVIDER_BASE_URL", f"http://127.0.0.1:{port}")
    monkeypatch.setenv("PROVIDER_HTTP_TIMEOUT_S", "0.15")
    monkeypatch.setenv("PAYMENT_RECONCILE_MAX_ATTEMPTS", "3")
    monkeypatch.setenv("PAYMENT_RECONCILE_BACKOFF_MS", "20")
    env = {
        "PROVIDER_DATABASE_URL": settings.provider_database_url,
        "PROVIDER_LAB": "true",
        "PROVIDER_FAULT_MODE": "normal",
        "PROVIDER_CLIENT_TIMEOUT_S": "0.15",
        "PROVIDER_VISIBILITY_DELAY_MS": "300",
        "PROVIDER_ENFORCE_IDEMPOTENCY": "false",
    }
    managed = start_provider(
        port=port, env=env, log_dir=tmp_path, run_id=f"test-{uuid.uuid4().hex[:6]}"
    )
    wait_healthy(managed.base_url, path="/provider/health")
    yield managed
    stop_process(managed)
    reset_experiment_005_state(engine)


@pytest.fixture
def api_client(
    provider_http: ManagedProcess, monkeypatch: pytest.MonkeyPatch
) -> Iterator[TestClient]:
    monkeypatch.setenv("PROVIDER_BASE_URL", provider_http.base_url)
    monkeypatch.setenv("EXPERIMENT_005_LAB", "true")
    from app.main import app

    with TestClient(app) as client:
        yield client


def test_happy_path_payment(api_client: TestClient) -> None:
    key = f"pay-happy-{uuid.uuid4()}"
    response = api_client.post(
        "/payments",
        json={"amount_minor": 1000, "currency": "USD", "recovery_strategy": "conservative"},
        headers={"Idempotency-Key": key},
    )
    assert response.status_code == 201
    body = response.json()
    assert body["status"] == "SUCCEEDED"
    assert body["attempt_count"] == 1
    replay = api_client.post(
        "/payments",
        json={"amount_minor": 1000, "currency": "USD", "recovery_strategy": "conservative"},
        headers={"Idempotency-Key": key},
    )
    assert replay.status_code == 201
    assert replay.json()["id"] == body["id"]
    assert replay.json()["replay"] is True


def test_same_key_different_payload_conflict(api_client: TestClient) -> None:
    key = f"pay-conflict-{uuid.uuid4()}"
    first = api_client.post(
        "/payments",
        json={"amount_minor": 1000, "currency": "USD"},
        headers={"Idempotency-Key": key},
    )
    assert first.status_code == 201
    second = api_client.post(
        "/payments",
        json={"amount_minor": 2000, "currency": "USD"},
        headers={"Idempotency-Key": key},
    )
    assert second.status_code == 409


def test_blind_retry_duplicates_external_charge(api_client: TestClient) -> None:
    key = f"pay-blind-{uuid.uuid4()}"
    response = api_client.post(
        "/payments",
        json={
            "amount_minor": 1500,
            "currency": "USD",
            "recovery_strategy": "blind_retry",
            "fault_mode": "lose_response",
        },
        headers={"Idempotency-Key": key},
    )
    assert response.status_code == 201
    body = response.json()
    assert body["status"] in {"SUCCEEDED", "MANUAL_REVIEW"}
    audit = api_client.get(f"/payments/{body['id']}/audit").json()
    assert audit["duplicate_external_charges"] >= 1
    assert len(audit["observed_charges"]) >= 2


def test_lookup_then_retry_recovers_without_duplicate(api_client: TestClient) -> None:
    key = f"pay-lookup-{uuid.uuid4()}"
    response = api_client.post(
        "/payments",
        json={
            "amount_minor": 1200,
            "currency": "USD",
            "recovery_strategy": "lookup_then_retry",
            "fault_mode": "lose_response",
        },
        headers={"Idempotency-Key": key},
    )
    assert response.status_code == 201
    body = response.json()
    assert body["status"] == "SUCCEEDED"
    audit = api_client.get(f"/payments/{body['id']}/audit").json()
    assert audit["duplicate_external_charges"] == 0
    assert len(audit["observed_charges"]) == 1


def test_conservative_keeps_unknown_then_reconciles(api_client: TestClient) -> None:
    key = f"pay-cons-{uuid.uuid4()}"
    response = api_client.post(
        "/payments",
        json={
            "amount_minor": 800,
            "currency": "USD",
            "recovery_strategy": "conservative",
            "fault_mode": "lose_response",
        },
        headers={"Idempotency-Key": key},
    )
    assert response.status_code == 201
    body = response.json()
    assert body["status"] == "UNKNOWN"
    replay = api_client.post(
        "/payments",
        json={
            "amount_minor": 800,
            "currency": "USD",
            "recovery_strategy": "conservative",
            "fault_mode": "lose_response",
        },
        headers={"Idempotency-Key": key},
    )
    assert replay.json()["status"] == "UNKNOWN"
    assert replay.json()["replay"] is True

    recon = api_client.post(f"/payments/{body['id']}/reconcile").json()
    assert recon["action"] == "resolved_success"
    assert recon["status"] == "SUCCEEDED"
    assert recon["duplicate_external_charges"] == 0


def test_delayed_visibility_not_found_is_not_nonexecution(api_client: TestClient) -> None:
    key = f"pay-delay-{uuid.uuid4()}"
    response = api_client.post(
        "/payments",
        json={
            "amount_minor": 900,
            "currency": "USD",
            "recovery_strategy": "conservative",
            "fault_mode": "lose_response_delayed_visibility",
        },
        headers={"Idempotency-Key": key},
    )
    assert response.status_code == 201
    body = response.json()
    assert body["status"] == "UNKNOWN"
    early = api_client.post(f"/payments/{body['id']}/reconcile").json()
    assert early["action"] == "keep_unknown_not_found"
    assert early["status"] == "UNKNOWN"
    time.sleep(0.35)
    later = api_client.post(f"/payments/{body['id']}/reconcile").json()
    assert later["action"] == "resolved_success"
    assert later["status"] == "SUCCEEDED"


def test_unsafe_lookup_retry_on_delayed_visibility_duplicates(api_client: TestClient) -> None:
    key = f"pay-unsafe-delay-{uuid.uuid4()}"
    response = api_client.post(
        "/payments",
        json={
            "amount_minor": 950,
            "currency": "USD",
            "recovery_strategy": "lookup_then_retry",
            "fault_mode": "lose_response_delayed_visibility",
        },
        headers={"Idempotency-Key": key},
    )
    assert response.status_code == 201
    body = response.json()
    audit = api_client.get(f"/payments/{body['id']}/audit").json()
    assert audit["duplicate_external_charges"] >= 1


def test_fail_before_commit_marks_failed(api_client: TestClient) -> None:
    key = f"pay-fail-{uuid.uuid4()}"
    response = api_client.post(
        "/payments",
        json={
            "amount_minor": 400,
            "currency": "USD",
            "recovery_strategy": "conservative",
            "fault_mode": "fail_before_commit",
        },
        headers={"Idempotency-Key": key},
    )
    assert response.status_code == 201
    assert response.json()["status"] == "FAILED"


def test_concurrent_same_key(api_client: TestClient) -> None:
    key = f"pay-conc-{uuid.uuid4()}"
    barrier = Barrier(6)

    def _one(_: int) -> tuple[int, str]:
        barrier.wait(timeout=5)
        response = api_client.post(
            "/payments",
            json={"amount_minor": 600, "currency": "USD"},
            headers={"Idempotency-Key": key},
        )
        return response.status_code, response.json().get("id", "")

    with ThreadPoolExecutor(max_workers=6) as pool:
        results = list(pool.map(_one, range(6)))
    ids = {payment_id for code, payment_id in results if code == 201 and payment_id}
    assert len(ids) == 1
    with SessionLocal() as session:
        from sqlalchemy import func, select

        from app.payments.models import PaymentOperation

        count = session.scalar(select(func.count()).select_from(PaymentOperation))
        assert count == 1


def test_crash_after_provider_commit_recovers_via_reconciliation(
    api_client: TestClient,
) -> None:
    key = f"pay-crash-{uuid.uuid4()}"
    with pytest.raises(RuntimeError, match="AFTER_PROVIDER_COMMIT"):
        execute_payment(
            idempotency_key=key,
            amount_minor=777,
            currency="USD",
            recovery_strategy="conservative",
            fault_mode="normal",
            crash_after="AFTER_PROVIDER_COMMIT_BEFORE_LOCAL_RESULT",
        )
    with SessionLocal() as session:
        from sqlalchemy import select

        from app.payments.models import PaymentOperation

        payment = session.scalar(
            select(PaymentOperation).where(PaymentOperation.idempotency_key == key)
        )
        assert payment is not None
        if payment.status == PaymentStatus.SUBMITTING.value:
            payment.status = PaymentStatus.UNKNOWN.value
            payment.next_reconciliation_at = None
            session.commit()
        payment_id = payment.id
    result = reconcile_payment(payment_id)
    assert result.action in {"resolved_success", "already_succeeded"}
    assert result.status == "SUCCEEDED"


def test_terminal_success_cannot_be_overwritten(api_client: TestClient) -> None:
    key = f"pay-term-{uuid.uuid4()}"
    created = api_client.post(
        "/payments",
        json={"amount_minor": 100, "currency": "USD"},
        headers={"Idempotency-Key": key},
    )
    payment_id = created.json()["id"]
    result = reconcile_payment(uuid.UUID(payment_id))
    assert result.status == "SUCCEEDED"
    assert result.action in {"audit_ok_single_charge", "discrepancy_unchanged"}
    assert created.json()["status"] == "SUCCEEDED"
