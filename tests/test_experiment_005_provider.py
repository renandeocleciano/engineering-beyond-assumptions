"""Provider simulator tests against the independent provider database."""

from __future__ import annotations

import os
import time
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from app.laboratory import require_laboratory_database_url, truncate_provider_tables
from provider.bootstrap import main as bootstrap_provider
from provider.main import app as provider_app
from provider.settings import ProviderSettings

pytestmark = pytest.mark.postgres


@pytest.fixture
def provider_lab(monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    settings = ProviderSettings()
    require_laboratory_database_url(settings.provider_database_url)
    monkeypatch.setenv("PROVIDER_LAB", "true")
    monkeypatch.setenv("PROVIDER_FAULT_MODE", "normal")
    monkeypatch.setenv("PROVIDER_ENFORCE_IDEMPOTENCY", "false")
    monkeypatch.setenv("PROVIDER_VISIBILITY_DELAY_MS", "300")
    monkeypatch.setenv("PROVIDER_FAULT_DELAY_MS", "50")
    monkeypatch.setenv("PROVIDER_CLIENT_TIMEOUT_S", "0.1")
    bootstrap_provider()
    truncate_provider_tables()
    with TestClient(provider_app) as client:
        yield client
    truncate_provider_tables()


def test_provider_health(provider_lab: TestClient) -> None:
    assert provider_lab.get("/provider/health").json()["status"] == "ok"


def test_charge_create_and_get(provider_lab: TestClient) -> None:
    ref = f"pay-{uuid4()}"
    created = provider_lab.post(
        "/provider/charges",
        json={
            "merchant_reference": ref,
            "amount_minor": 500,
            "currency": "USD",
            "request_fingerprint": "abc",
        },
    )
    assert created.status_code == 201
    body = created.json()
    charge_id = body["id"]
    got = provider_lab.get(f"/provider/charges/{charge_id}")
    assert got.status_code == 200
    assert got.json()["merchant_reference"] == ref


def test_repeated_charges_without_idempotency(provider_lab: TestClient) -> None:
    ref = f"pay-{uuid4()}"
    payload = {
        "merchant_reference": ref,
        "amount_minor": 700,
        "currency": "USD",
        "request_fingerprint": "fp1",
    }
    first = provider_lab.post("/provider/charges", json=payload)
    second = provider_lab.post("/provider/charges", json=payload)
    assert first.status_code == 201
    assert second.status_code == 201
    assert first.json()["id"] != second.json()["id"]
    listed = provider_lab.get(f"/provider/charges/by-reference/{ref}").json()
    assert listed["count"] == 2


def test_fail_before_commit_creates_nothing(provider_lab: TestClient) -> None:
    ref = f"pay-{uuid4()}"
    response = provider_lab.post(
        "/provider/charges",
        json={
            "merchant_reference": ref,
            "amount_minor": 100,
            "currency": "USD",
            "fault_mode": "fail_before_commit",
        },
    )
    assert response.status_code == 502
    listed = provider_lab.get(f"/provider/charges/by-reference/{ref}").json()
    assert listed["count"] == 0


def test_delayed_visibility(provider_lab: TestClient) -> None:
    ref = f"pay-{uuid4()}"
    created = provider_lab.post(
        "/provider/charges",
        json={
            "merchant_reference": ref,
            "amount_minor": 100,
            "currency": "USD",
            "fault_mode": "delayed_visibility",
        },
    )
    assert created.status_code == 201
    immediate = provider_lab.get(f"/provider/charges/by-reference/{ref}").json()
    assert immediate["count"] == 0
    hidden = provider_lab.get(
        f"/provider/charges/by-reference/{ref}",
        params={"include_hidden": True},
    ).json()
    assert hidden["count"] == 1
    time.sleep(0.35)
    later = provider_lab.get(f"/provider/charges/by-reference/{ref}").json()
    assert later["count"] == 1


def test_concurrent_charges_same_reference(provider_lab: TestClient) -> None:
    ref = f"pay-{uuid4()}"
    barrier = Barrier(4)
    payload = {
        "merchant_reference": ref,
        "amount_minor": 250,
        "currency": "USD",
        "request_fingerprint": "concurrent",
    }

    def _one(_: int) -> int:
        barrier.wait(timeout=5)
        status = provider_lab.post("/provider/charges", json=payload).status_code
        return int(status)

    with ThreadPoolExecutor(max_workers=4) as pool:
        codes = list(pool.map(_one, range(4)))
    assert codes.count(201) == 4
    listed = provider_lab.get(f"/provider/charges/by-reference/{ref}").json()
    assert listed["count"] == 4


def test_provider_idempotent_mode(
    provider_lab: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PROVIDER_ENFORCE_IDEMPOTENCY", "true")
    ref = f"pay-{uuid4()}"
    key = f"idem-{uuid4()}"
    payload = {
        "merchant_reference": ref,
        "amount_minor": 100,
        "currency": "USD",
        "request_fingerprint": "same",
    }
    first = provider_lab.post(
        "/provider/charges", json=payload, headers={"Idempotency-Key": key}
    )
    second = provider_lab.post(
        "/provider/charges", json=payload, headers={"Idempotency-Key": key}
    )
    assert first.status_code == 201
    assert second.status_code == 201
    assert first.json()["id"] == second.json()["id"]
    assert second.json()["idempotent_replay"] is True


def test_lab_reset_requires_lab_mode(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PROVIDER_LAB", "false")
    with TestClient(provider_app) as client:
        response = client.post("/lab/provider/reset")
        assert response.status_code == 404


def test_provider_db_is_separate_from_api() -> None:
    api_url = os.environ.get("DATABASE_URL", "")
    provider_url = ProviderSettings().provider_database_url
    assert "experiments_provider" in provider_url
    if api_url:
        assert api_url != provider_url
