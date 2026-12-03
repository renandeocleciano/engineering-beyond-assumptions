"""Scenario A–I integration tests (real PostgreSQL + RabbitMQ + provider)."""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from pathlib import Path

import pytest

from app.laboratory import require_laboratory_database_url
from experiments.experiment_005.lifecycle import (
    ManagedProcess,
    choose_available_port,
    start_provider,
    stop_process,
    wait_healthy,
)
from experiments.experiment_006.scenarios import run_scenario
from provider.bootstrap import main as bootstrap_provider
from provider.settings import ProviderSettings

pytestmark = [pytest.mark.postgres, pytest.mark.rabbitmq]


@pytest.fixture
def provider_http(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[ManagedProcess]:
    settings = ProviderSettings()
    require_laboratory_database_url()
    require_laboratory_database_url(settings.provider_database_url)
    bootstrap_provider()
    port = choose_available_port(8031)
    monkeypatch.setenv("PROVIDER_LAB", "true")
    monkeypatch.setenv("EXPERIMENT_005_LAB", "true")
    monkeypatch.setenv("EXPERIMENT_006_LAB", "true")
    monkeypatch.setenv("PAYMENT_PUBLICATION_MODE", "outbox")
    monkeypatch.setenv("PROVIDER_BASE_URL", f"http://127.0.0.1:{port}")
    monkeypatch.setenv("PROVIDER_HTTP_TIMEOUT_S", "0.15")
    env = {
        "PROVIDER_DATABASE_URL": settings.provider_database_url,
        "PROVIDER_LAB": "true",
        "PROVIDER_FAULT_MODE": "normal",
        "PROVIDER_CLIENT_TIMEOUT_S": "0.15",
        "PROVIDER_VISIBILITY_DELAY_MS": "50",
        "PROVIDER_ENFORCE_IDEMPOTENCY": "false",
    }
    managed = start_provider(
        port=port, env=env, log_dir=tmp_path, run_id=f"exp006-{uuid.uuid4().hex[:6]}"
    )
    wait_healthy(managed.base_url, path="/provider/health")
    yield managed
    stop_process(managed)


@pytest.mark.parametrize("scenario", list("ABCDEFGHI"))
def test_scenario(scenario: str, provider_http: ManagedProcess) -> None:
    del provider_http
    result = run_scenario(scenario, repetition=1)
    assert result.ok, result.evidence
