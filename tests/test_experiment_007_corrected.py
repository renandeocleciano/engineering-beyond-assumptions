"""Corrected Exp007 evidence cells (multi-process, RabbitMQ, DLQ, UNKNOWN)."""

from __future__ import annotations

import pytest

from experiments.experiment_007.corrected_scenarios import run_corrected_scenario

pytestmark = [pytest.mark.postgres, pytest.mark.rabbitmq]


@pytest.mark.parametrize("name", ["R", "U"])
def test_corrected_crash_and_unknown(name: str) -> None:
    result = run_corrected_scenario(name, repetition=1)
    assert result.ok, result.evidence
    assert result.evidence.get("duplicate_business_effects") == 0


def test_corrected_physical_dlq() -> None:
    result = run_corrected_scenario("D", repetition=1)
    assert result.ok, result.evidence
    assert result.evidence.get("poison_routed_to_dlq") is True
    assert result.evidence.get("effects_count") == 1


def test_corrected_multiprocess_smoke() -> None:
    result = run_corrected_scenario("G", repetition=1)
    assert result.ok, result.evidence
    workers = result.evidence.get("worker_processes") or []
    assert len(workers) == 4
    assert all(w.get("pid") for w in workers)
    assert int(result.evidence.get("downstream_http_attempts") or 0) >= 16
