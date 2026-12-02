"""Reconciliation worker and escalation tests."""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier

import pytest

from app.db import SessionLocal, engine
from app.laboratory import require_laboratory_database_url, reset_experiment_005_state
from app.payments.models import PaymentOperation
from app.payments.provider_client import ProviderClient
from app.payments.reconciliation import reconcile_payment, run_reconciliation_pass
from app.payments.service import apply_provider_unknown, create_or_get_payment
from app.payments.states import PaymentStatus
from app.payments.submissions import (
    claim_for_submission,
    complete_attempt,
    mark_attempt_dispatched,
)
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
    port = choose_available_port(8031)
    monkeypatch.setenv("PROVIDER_LAB", "true")
    monkeypatch.setenv("EXPERIMENT_005_LAB", "true")
    monkeypatch.setenv("PROVIDER_BASE_URL", f"http://127.0.0.1:{port}")
    monkeypatch.setenv("PROVIDER_HTTP_TIMEOUT_S", "0.15")
    monkeypatch.setenv("PAYMENT_RECONCILE_MAX_ATTEMPTS", "2")
    monkeypatch.setenv("PAYMENT_RECONCILE_BACKOFF_MS", "10")
    env = {
        "PROVIDER_DATABASE_URL": settings.provider_database_url,
        "PROVIDER_LAB": "true",
        "PROVIDER_CLIENT_TIMEOUT_S": "0.15",
        "PROVIDER_ENFORCE_IDEMPOTENCY": "false",
    }
    managed = start_provider(
        port=port, env=env, log_dir=tmp_path, run_id=f"recon-{uuid.uuid4().hex[:6]}"
    )
    wait_healthy(managed.base_url, path="/provider/health")
    yield managed
    stop_process(managed)
    reset_experiment_005_state(engine)


def _unknown_payment() -> uuid.UUID:
    with SessionLocal() as session:
        payment, _ = create_or_get_payment(
            session,
            idempotency_key=f"recon-{uuid.uuid4()}",
            amount_minor=100,
            currency="USD",
            recovery_strategy="conservative",
        )
        session.commit()
        session.refresh(payment)
        payment_id = payment.id
    with SessionLocal() as session:
        _payment, attempt = claim_for_submission(session, payment_id, owner="setup")
        mark_attempt_dispatched(session, attempt.id)
        row = session.get(PaymentOperation, payment_id)
        assert row is not None
        apply_provider_unknown(session, row, error="forced")
        complete_attempt(session, attempt.id)
        session.commit()
    return payment_id


def test_concurrent_reconciliation_workers(provider_http: ManagedProcess) -> None:
    with SessionLocal() as session:
        payment, _ = create_or_get_payment(
            session,
            idempotency_key=f"recon-c-{uuid.uuid4()}",
            amount_minor=333,
            currency="USD",
            recovery_strategy="conservative",
        )
        session.commit()
        session.refresh(payment)
        payment_id = payment.id
        merchant_reference = payment.merchant_reference
        fingerprint = payment.request_fingerprint

    client = ProviderClient(base_url=provider_http.base_url)
    created = client.create_charge(
        merchant_reference=merchant_reference,
        amount_minor=333,
        currency="USD",
        request_fingerprint=fingerprint,
    )
    assert created.ok

    with SessionLocal() as session:
        row = session.get(PaymentOperation, payment_id)
        assert row is not None
        row.status = PaymentStatus.UNKNOWN.value
        row.next_reconciliation_at = None
        session.commit()

    barrier = Barrier(4)

    def _one(worker: int) -> str:
        barrier.wait(timeout=5)
        return reconcile_payment(payment_id, owner=f"w-{worker}").action

    with ThreadPoolExecutor(max_workers=4) as pool:
        actions = list(pool.map(_one, range(4)))
    assert "resolved_success" in actions or "already_succeeded" in actions
    with SessionLocal() as session:
        row = session.get(PaymentOperation, payment_id)
        assert row is not None
        assert row.status == PaymentStatus.SUCCEEDED.value


def test_escalation_when_provider_unavailable(
    provider_http: ManagedProcess, monkeypatch: pytest.MonkeyPatch
) -> None:
    payment_id = _unknown_payment()
    stop_process(provider_http)
    monkeypatch.setenv("PAYMENT_RECONCILE_MAX_ATTEMPTS", "2")
    actions: list[str] = []
    for _ in range(3):
        result = reconcile_payment(payment_id)
        actions.append(result.action)
        if result.action.startswith("escalated"):
            break
    assert any(action.startswith("escalated") for action in actions)
    with SessionLocal() as session:
        row = session.get(PaymentOperation, payment_id)
        assert row is not None
        assert row.status == PaymentStatus.MANUAL_REVIEW.value


def test_reconciliation_pass_lists_eligible(provider_http: ManagedProcess) -> None:
    payment_id = _unknown_payment()
    with SessionLocal() as session:
        row = session.get(PaymentOperation, payment_id)
        assert row is not None
        ref = row.merchant_reference
        fp = row.request_fingerprint
    client = ProviderClient(base_url=provider_http.base_url)
    assert client.create_charge(
        merchant_reference=ref,
        amount_minor=100,
        currency="USD",
        request_fingerprint=fp,
    ).ok
    results = run_reconciliation_pass(limit=10)
    assert any(
        item.payment_id == payment_id and item.action == "resolved_success" for item in results
    )
