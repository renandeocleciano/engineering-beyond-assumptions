"""Circuit breaker state-machine tests (Experiment 007)."""

from __future__ import annotations

import time

from consumer.breaker import BreakerConfig, BreakerState, CircuitBreaker


def test_closed_to_open_on_failure_threshold() -> None:
    breaker = CircuitBreaker(
        config=BreakerConfig(
            failure_threshold=0.5,
            minimum_requests=4,
            window_seconds=5.0,
            open_seconds=10.0,
        )
    )
    for _ in range(2):
        assert breaker.allow()[0] is True
        breaker.record(success=True)
    for _ in range(2):
        assert breaker.allow()[0] is True
        breaker.record(success=False, kind="http_503")
    assert breaker.state == BreakerState.OPEN


def test_open_rejects_until_half_open() -> None:
    breaker = CircuitBreaker(
        config=BreakerConfig(
            failure_threshold=0.5,
            minimum_requests=2,
            window_seconds=5.0,
            open_seconds=0.05,
            half_open_max_probes=1,
        )
    )
    breaker.allow()
    breaker.record(success=False, kind="http_503")
    breaker.allow()
    breaker.record(success=False, kind="http_503")
    assert breaker.state == BreakerState.OPEN
    allowed, reason = breaker.allow()
    assert allowed is False
    assert reason == "open"
    time.sleep(0.06)
    allowed, reason = breaker.allow()
    assert allowed is True
    assert reason == "half_open_probe"
    assert breaker.state == BreakerState.HALF_OPEN


def test_half_open_admission_limit_and_recovery() -> None:
    breaker = CircuitBreaker(
        config=BreakerConfig(
            failure_threshold=0.5,
            minimum_requests=2,
            window_seconds=5.0,
            open_seconds=0.01,
            half_open_max_probes=1,
        )
    )
    breaker.allow()
    breaker.record(success=False)
    breaker.allow()
    breaker.record(success=False)
    assert breaker.state == BreakerState.OPEN
    time.sleep(0.02)
    assert breaker.allow()[0] is True
    assert breaker.allow()[0] is False  # second probe denied
    breaker.record(success=True)
    assert breaker.state == BreakerState.CLOSED


def test_half_open_failed_probe_reopens() -> None:
    breaker = CircuitBreaker(
        config=BreakerConfig(
            failure_threshold=0.5,
            minimum_requests=2,
            window_seconds=5.0,
            open_seconds=0.01,
            half_open_max_probes=2,
        )
    )
    breaker.allow()
    breaker.record(success=False)
    breaker.allow()
    breaker.record(success=False)
    time.sleep(0.02)
    assert breaker.allow()[0] is True
    breaker.record(success=False, kind="http_503")
    assert breaker.state == BreakerState.OPEN
    assert breaker.metrics.reopen_events == 1


def test_permanent_errors_do_not_open_breaker() -> None:
    breaker = CircuitBreaker(
        config=BreakerConfig(failure_threshold=0.1, minimum_requests=2, window_seconds=5.0)
    )
    breaker.allow()
    breaker.record(success=False, kind="permanent")
    breaker.allow()
    breaker.record(success=False, kind="permanent")
    assert breaker.state == BreakerState.CLOSED


def test_failure_window_expiration() -> None:
    breaker = CircuitBreaker(
        config=BreakerConfig(
            failure_threshold=0.5,
            minimum_requests=2,
            window_seconds=0.05,
            open_seconds=10.0,
        )
    )
    breaker.allow()
    breaker.record(success=False)
    time.sleep(0.06)
    breaker.allow()
    breaker.record(success=False)
    # Only one failure remains in the window after prune on second record.
    assert breaker.state == BreakerState.CLOSED
