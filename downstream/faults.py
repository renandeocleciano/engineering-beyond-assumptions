"""Deterministic laboratory fault engine for the downstream service."""

from __future__ import annotations

import hashlib
import random
import time
from dataclasses import dataclass

from downstream.metrics import gate, metrics
from downstream.settings import DownstreamSettings


@dataclass
class FaultDecision:
    allow: bool
    status_code: int | None = None
    delay_ms: float = 0.0
    reason: str = "ok"
    commit_then_timeout: bool = False
    permanent: bool = False


def _rng(seed: int, operation_key: str) -> random.Random:
    digest = hashlib.sha256(f"{seed}:{operation_key}".encode()).hexdigest()
    return random.Random(int(digest[:16], 16))


def effective_capacity(settings: DownstreamSettings) -> int:
    phase = settings.downstream_phase
    if phase == "recovering" or settings.downstream_fault_mode == "recovering":
        return max(1, settings.downstream_recovering_capacity)
    return max(1, settings.downstream_max_concurrency)


def decide_fault(
    *,
    operation_id: str,
    settings: DownstreamSettings | None = None,
) -> FaultDecision:
    settings = settings or DownstreamSettings()
    mode = settings.downstream_fault_mode
    phase = settings.downstream_phase
    if phase in {"unavailable", "degraded", "recovering", "healthy", "outage"}:
        if phase == "unavailable" or phase == "outage":
            mode = "unavailable"
        elif phase == "degraded":
            mode = "degraded"
        elif phase == "recovering":
            mode = "recovering"
        elif phase == "healthy" and mode not in {
            "slow",
            "commit_then_timeout",
            "capacity_limited",
            "permanent_business_failure",
        }:
            mode = "healthy"

    metrics.phase = phase
    capacity = effective_capacity(settings)
    gate.configure(capacity)

    if mode == "unavailable":
        return FaultDecision(False, status_code=503, reason="unavailable")

    if mode == "permanent_business_failure":
        return FaultDecision(
            False, status_code=422, reason="permanent_business_failure", permanent=True
        )

    acquired = gate.try_acquire(timeout_s=0.0)
    if not acquired:
        if settings.downstream_capacity_policy == "delay":
            delay = settings.downstream_capacity_delay_ms
            if not gate.try_acquire(timeout_s=delay / 1000.0):
                return FaultDecision(False, status_code=503, reason="capacity_exhausted")
        else:
            return FaultDecision(False, status_code=503, reason="capacity_exhausted")

    # Caller must release on all paths that acquired.
    if mode in {"slow", "healthy", "degraded", "recovering"}:
        delay = settings.downstream_latency_ms
    else:
        delay = 0.0

    if mode == "commit_then_timeout":
        return FaultDecision(
            True,
            delay_ms=settings.downstream_commit_timeout_delay_ms,
            reason="commit_then_timeout",
            commit_then_timeout=True,
        )

    if mode == "degraded":
        rng = _rng(settings.downstream_fault_seed, operation_id)
        if rng.random() > settings.downstream_degraded_success_rate:
            gate.release()
            return FaultDecision(False, status_code=503, reason="degraded_reject", delay_ms=delay)
        return FaultDecision(True, delay_ms=delay, reason="degraded_ok")

    if mode == "recovering":
        return FaultDecision(True, delay_ms=delay, reason="recovering_ok")

    if mode == "capacity_limited":
        return FaultDecision(True, delay_ms=delay, reason="capacity_ok")

    if mode == "slow":
        return FaultDecision(
            True,
            delay_ms=max(delay, settings.downstream_latency_ms),
            reason="slow",
        )

    return FaultDecision(True, delay_ms=delay, reason="healthy")


def sleep_ms(delay_ms: float) -> None:
    if delay_ms > 0:
        time.sleep(delay_ms / 1000.0)
