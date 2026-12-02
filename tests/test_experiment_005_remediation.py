"""Targeted Exp005 remediation: lease safety, post-success audit, idempotent replay."""

from __future__ import annotations

import time
import uuid
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier

import pytest
from sqlalchemy import select

from app.db import SessionLocal, engine
from app.laboratory import require_laboratory_database_url, reset_experiment_005_state
from app.payments.metrics import ProviderCallMetrics
from app.payments.models import (
    PaymentExternalDiscrepancy,
    PaymentObservedCharge,
    PaymentOperation,
    PaymentSubmissionAttempt,
)
from app.payments.provider_client import ProviderClient
from app.payments.reconciliation import audit_external_charges, reconcile_payment
from app.payments.service import apply_provider_success, create_or_get_payment, execute_payment
from app.payments.states import PaymentStatus
from app.payments.submissions import (
    SubmissionNotAuthorized,
    abandon_expired_submission,
    claim_for_submission,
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
    port = choose_available_port(8041)
    monkeypatch.setenv("PROVIDER_LAB", "true")
    monkeypatch.setenv("EXPERIMENT_005_LAB", "true")
    monkeypatch.setenv("PROVIDER_BASE_URL", f"http://127.0.0.1:{port}")
    monkeypatch.setenv("PROVIDER_HTTP_TIMEOUT_S", "0.15")
    env = {
        "PROVIDER_DATABASE_URL": settings.provider_database_url,
        "PROVIDER_LAB": "true",
        "PROVIDER_CLIENT_TIMEOUT_S": "0.15",
        "PROVIDER_VISIBILITY_DELAY_MS": "300",
        "PROVIDER_ENFORCE_IDEMPOTENCY": "false",
    }
    managed = start_provider(
        port=port, env=env, log_dir=tmp_path, run_id=f"rem-{uuid.uuid4().hex[:6]}"
    )
    wait_healthy(managed.base_url, path="/provider/health")
    yield managed
    stop_process(managed)
    reset_experiment_005_state(engine)


def test_lease_expiry_forces_reconcile_not_resubmit(provider_http: ManagedProcess) -> None:
    with SessionLocal() as session:
        payment, _ = create_or_get_payment(
            session,
            idempotency_key=f"lease-{uuid.uuid4()}",
            amount_minor=100,
            currency="USD",
            recovery_strategy="conservative",
        )
        session.commit()
        session.refresh(payment)
        payment_id = payment.id

    with SessionLocal() as session:
        payment, attempt = claim_for_submission(
            session, payment_id, owner="worker-a", lease_s=0.05
        )
        mark_attempt_dispatched(session, attempt.id)
        session.commit()

    time.sleep(0.08)

    with SessionLocal() as session:
        with pytest.raises(SubmissionNotAuthorized, match="reconcile"):
            claim_for_submission(session, payment_id, owner="worker-b", lease_s=5.0)
        session.commit()
        row = session.get(PaymentOperation, payment_id)
        assert row is not None
        assert row.status == PaymentStatus.UNKNOWN.value
        attempts = list(
            session.scalars(
                select(PaymentSubmissionAttempt).where(
                    PaymentSubmissionAttempt.payment_operation_id == payment_id
                )
            )
        )
        assert attempts
        assert all(a.status == "ABANDONED" for a in attempts)


def test_worker_b_cannot_charge_while_worker_a_holds_lease(
    provider_http: ManagedProcess,
) -> None:
    with SessionLocal() as session:
        payment, _ = create_or_get_payment(
            session,
            idempotency_key=f"hold-{uuid.uuid4()}",
            amount_minor=100,
            currency="USD",
            recovery_strategy="conservative",
        )
        session.commit()
        session.refresh(payment)
        payment_id = payment.id
    with SessionLocal() as session:
        claim_for_submission(session, payment_id, owner="worker-a", lease_s=30.0)
        session.commit()
    with SessionLocal() as session:
        with pytest.raises(SubmissionNotAuthorized, match="another worker"):
            claim_for_submission(session, payment_id, owner="worker-b", lease_s=30.0)


def test_provider_commits_after_ownership_lost_then_reconcile(
    provider_http: ManagedProcess, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PROVIDER_BASE_URL", provider_http.base_url)
    metrics = ProviderCallMetrics()
    client = ProviderClient(base_url=provider_http.base_url, metrics=metrics)
    with SessionLocal() as session:
        payment, _ = create_or_get_payment(
            session,
            idempotency_key=f"lost-{uuid.uuid4()}",
            amount_minor=222,
            currency="USD",
            recovery_strategy="conservative",
        )
        session.commit()
        session.refresh(payment)
        payment_id = payment.id
        ref = payment.merchant_reference
        fp = payment.request_fingerprint

    with SessionLocal() as session:
        payment, attempt = claim_for_submission(
            session, payment_id, owner="worker-a", lease_s=0.05
        )
        mark_attempt_dispatched(session, attempt.id)
        session.commit()
    time.sleep(0.08)
    with SessionLocal() as session:
        row = session.get(PaymentOperation, payment_id)
        assert row is not None
        abandon_expired_submission(session, row, reason="forced_expire")
        session.commit()

    # Original in-flight style commit after ownership lost.
    created = client.create_charge(
        merchant_reference=ref,
        amount_minor=222,
        currency="USD",
        request_fingerprint=fp,
        purpose="normal_submission",
    )
    assert created.ok
    result = reconcile_payment(payment_id, client=client, metrics=metrics)
    assert result.action == "resolved_success"
    assert result.status == "SUCCEEDED"
    snap = metrics.snapshot()
    assert snap["provider_charge_submissions"] >= 1
    assert snap["provider_status_lookups"] >= 1


def test_crash_after_claim_before_http_stays_ambiguous(
    provider_http: ManagedProcess, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PROVIDER_BASE_URL", provider_http.base_url)
    key = f"crash-claim-{uuid.uuid4()}"
    with pytest.raises(RuntimeError, match="AFTER_SUBMISSION_CLAIM_BEFORE_HTTP"):
        execute_payment(
            idempotency_key=key,
            amount_minor=100,
            currency="USD",
            recovery_strategy="conservative",
            crash_after="AFTER_SUBMISSION_CLAIM_BEFORE_HTTP",
        )
    with SessionLocal() as session:
        from sqlalchemy import select

        payment = session.scalar(
            select(PaymentOperation).where(PaymentOperation.idempotency_key == key)
        )
        assert payment is not None
        assert payment.status == PaymentStatus.SUBMITTING.value
        attempts = list(
            session.scalars(
                select(PaymentSubmissionAttempt).where(
                    PaymentSubmissionAttempt.payment_operation_id == payment.id
                )
            )
        )
        assert len(attempts) == 1
        assert attempts[0].status == "CLAIMED"


def test_stale_worker_success_after_reconcile_does_not_duplicate_charge(
    provider_http: ManagedProcess, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PROVIDER_BASE_URL", provider_http.base_url)
    client = ProviderClient(base_url=provider_http.base_url)
    with SessionLocal() as session:
        payment, _ = create_or_get_payment(
            session,
            idempotency_key=f"stale-{uuid.uuid4()}",
            amount_minor=300,
            currency="USD",
            recovery_strategy="conservative",
        )
        session.commit()
        session.refresh(payment)
        payment_id = payment.id
        ref = payment.merchant_reference
        fp = payment.request_fingerprint
    created = client.create_charge(
        merchant_reference=ref,
        amount_minor=300,
        currency="USD",
        request_fingerprint=fp,
    )
    assert created.ok and created.charge_id is not None
    with SessionLocal() as session:
        row = session.get(PaymentOperation, payment_id)
        assert row is not None
        row.status = PaymentStatus.UNKNOWN.value
        session.commit()
    result = reconcile_payment(payment_id, client=client)
    assert result.status == "SUCCEEDED"
    # Stale worker A "returns" with same charge id.
    with SessionLocal() as session:
        row = session.get(PaymentOperation, payment_id)
        assert row is not None
        apply_provider_success(session, row, charge_id=created.charge_id)
        session.commit()
        row = session.get(PaymentOperation, payment_id)
        assert row is not None
        assert row.status == PaymentStatus.SUCCEEDED.value
        from sqlalchemy import func, select

        count = session.scalar(
            select(func.count()).select_from(PaymentObservedCharge).where(
                PaymentObservedCharge.payment_operation_id == payment_id
            )
        )
        assert count == 1


def test_post_success_late_duplicate_opens_discrepancy(
    provider_http: ManagedProcess, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PROVIDER_BASE_URL", provider_http.base_url)
    client = ProviderClient(base_url=provider_http.base_url)
    outcome = execute_payment(
        idempotency_key=f"late-{uuid.uuid4()}",
        amount_minor=400,
        currency="USD",
        recovery_strategy="conservative",
        provider=client,
    )
    assert outcome.payment.status == PaymentStatus.SUCCEEDED.value
    payment_id = outcome.payment.id
    ref = outcome.payment.merchant_reference
    fp = outcome.payment.request_fingerprint
    # Second independent charge (non-idempotent provider).
    second = client.create_charge(
        merchant_reference=ref,
        amount_minor=400,
        currency="USD",
        request_fingerprint=fp,
        purpose="normal_submission",
    )
    assert second.ok
    assert second.charge_id != outcome.payment.provider_charge_id
    audit = audit_external_charges(payment_id, client=client)
    assert audit.status == "SUCCEEDED"
    assert audit.external_discrepancy_status == "open"
    assert audit.duplicate_external_charges >= 1
    # Repeated audit does not create a second open discrepancy row.
    audit2 = audit_external_charges(payment_id, client=client)
    assert audit2.action in {"discrepancy_open", "discrepancy_unchanged"}
    with SessionLocal() as session:
        from sqlalchemy import func, select

        open_count = session.scalar(
            select(func.count()).select_from(PaymentExternalDiscrepancy).where(
                PaymentExternalDiscrepancy.payment_operation_id == payment_id,
                PaymentExternalDiscrepancy.status == "open",
            )
        )
        assert open_count == 1
        row = session.get(PaymentOperation, payment_id)
        assert row is not None
        assert row.status == PaymentStatus.SUCCEEDED.value


def test_post_success_delayed_visibility_then_detect(
    provider_http: ManagedProcess, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PROVIDER_BASE_URL", provider_http.base_url)
    client = ProviderClient(base_url=provider_http.base_url)
    outcome = execute_payment(
        idempotency_key=f"delay-dup-{uuid.uuid4()}",
        amount_minor=410,
        currency="USD",
        provider=client,
    )
    payment_id = outcome.payment.id
    ref = outcome.payment.merchant_reference
    fp = outcome.payment.request_fingerprint
    hidden = client.create_charge(
        merchant_reference=ref,
        amount_minor=410,
        currency="USD",
        request_fingerprint=fp,
        fault_mode="delayed_visibility",
    )
    assert hidden.ok
    early = audit_external_charges(payment_id, client=client)
    # Ordinary API may still see only the first visible charge.
    assert early.status == "SUCCEEDED"
    time.sleep(0.35)
    later = audit_external_charges(payment_id, client=client)
    assert later.duplicate_external_charges >= 1
    assert later.external_discrepancy_status == "open"


def test_concurrent_post_success_auditors(
    provider_http: ManagedProcess, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PROVIDER_BASE_URL", provider_http.base_url)
    client = ProviderClient(base_url=provider_http.base_url)
    outcome = execute_payment(
        idempotency_key=f"conc-audit-{uuid.uuid4()}",
        amount_minor=420,
        currency="USD",
        provider=client,
    )
    payment_id = outcome.payment.id
    ref = outcome.payment.merchant_reference
    fp = outcome.payment.request_fingerprint
    client.create_charge(
        merchant_reference=ref,
        amount_minor=420,
        currency="USD",
        request_fingerprint=fp,
    )
    barrier = Barrier(4)

    def _one(_: int) -> str:
        barrier.wait(timeout=5)
        return audit_external_charges(payment_id, client=client).external_discrepancy_status

    with ThreadPoolExecutor(max_workers=4) as pool:
        statuses = list(pool.map(_one, range(4)))
    assert all(status == "open" for status in statuses)


def test_provider_idempotent_two_real_http_submissions(
    provider_http: ManagedProcess, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PROVIDER_BASE_URL", provider_http.base_url)
    monkeypatch.setenv("PROVIDER_ENFORCE_IDEMPOTENCY", "true")
    # Reconfigure running provider process via lab endpoint.
    import httpx

    with httpx.Client(base_url=provider_http.base_url, timeout=2.0) as http:
        cfg = http.post(
            "/lab/provider/configure",
            json={"enforce_idempotency": True},
        )
        assert cfg.status_code == 200
    metrics = ProviderCallMetrics()
    client = ProviderClient(base_url=provider_http.base_url, metrics=metrics)
    key = f"idem-rep-{uuid.uuid4()}"
    first = execute_payment(
        idempotency_key=key,
        amount_minor=500,
        currency="USD",
        recovery_strategy="provider_idempotent",
        fault_mode="lose_response",
        provider=client,
        metrics=metrics,
    )
    assert first.payment.status == PaymentStatus.UNKNOWN.value
    # Second real HTTP submission with same key+payload after ambiguity.
    second = client.create_charge(
        merchant_reference=first.payment.merchant_reference,
        amount_minor=500,
        currency="USD",
        request_fingerprint=first.payment.request_fingerprint,
        idempotency_key=key,
        purpose="normal_submission",
    )
    assert second.ok
    assert second.idempotent_replay is True
    snap = metrics.snapshot()
    assert snap["provider_charge_submissions"] >= 2
    # Provider DB must have exactly one charge for this reference.
    from experiments.experiment_005.metrics import provider_charge_snapshot

    provider_snap = provider_charge_snapshot(
        merchant_references=[first.payment.merchant_reference]
    )
    assert provider_snap["provider_committed_charges"] == 1
    # Conflict on changed payload
    conflict = client.create_charge(
        merchant_reference=first.payment.merchant_reference,
        amount_minor=999,
        currency="USD",
        request_fingerprint="different",
        idempotency_key=key,
    )
    assert conflict.ok is False
    assert conflict.status_code == 409


def test_metrics_separate_purposes(
    provider_http: ManagedProcess, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PROVIDER_BASE_URL", provider_http.base_url)
    metrics = ProviderCallMetrics()
    client = ProviderClient(base_url=provider_http.base_url, metrics=metrics)
    execute_payment(
        idempotency_key=f"metrics-{uuid.uuid4()}",
        amount_minor=100,
        currency="USD",
        recovery_strategy="lookup_then_retry",
        fault_mode="lose_response",
        provider=client,
        metrics=metrics,
    )
    snap = metrics.snapshot()
    assert snap["metrics_schema_version"] == 2
    assert snap["provider_charge_submissions"] >= 1
    assert snap["provider_status_lookups"] >= 1
    assert snap["provider_timeouts"] >= 1
    assert "charge:normal_submission" in snap["by_purpose"]
    assert "lookup:lookup_before_retry" in snap["by_purpose"]
