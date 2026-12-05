"""Local Circuit Breaker state machine (Experiment 007)."""

from __future__ import annotations

import threading
import time
from collections import deque
from dataclasses import dataclass, field
from enum import StrEnum


class BreakerState(StrEnum):
    CLOSED = "CLOSED"
    OPEN = "OPEN"
    HALF_OPEN = "HALF_OPEN"


@dataclass
class BreakerConfig:
    failure_threshold: float = 0.5
    minimum_requests: int = 5
    window_seconds: float = 10.0
    open_seconds: float = 2.0
    half_open_max_probes: int = 1
    timeout_is_failure: bool = True
    http_503_is_failure: bool = True
    # permanent business errors never count as breaker failures


@dataclass
class BreakerMetrics:
    closed_duration_s: float = 0.0
    open_duration_s: float = 0.0
    half_open_duration_s: float = 0.0
    transitions: int = 0
    local_rejections: int = 0
    probe_admissions: int = 0
    probe_successes: int = 0
    probe_failures: int = 0
    reopen_events: int = 0


@dataclass
class CircuitBreaker:
    name: str = "downstream"
    config: BreakerConfig = field(default_factory=BreakerConfig)
    state: BreakerState = BreakerState.CLOSED
    opened_at: float | None = None
    half_open_probes: int = 0
    outcomes: deque[tuple[float, bool]] = field(default_factory=deque)
    metrics: BreakerMetrics = field(default_factory=BreakerMetrics)
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)
    _state_entered_at: float = field(default_factory=time.monotonic)

    def _accrue(self, now: float) -> None:
        elapsed = now - self._state_entered_at
        if self.state == BreakerState.CLOSED:
            self.metrics.closed_duration_s += elapsed
        elif self.state == BreakerState.OPEN:
            self.metrics.open_duration_s += elapsed
        else:
            self.metrics.half_open_duration_s += elapsed
        self._state_entered_at = now

    def _transition(self, new_state: BreakerState, *, now: float) -> None:
        if new_state == self.state:
            return
        self._accrue(now)
        if self.state == BreakerState.HALF_OPEN and new_state == BreakerState.OPEN:
            self.metrics.reopen_events += 1
        self.state = new_state
        self.metrics.transitions += 1
        if new_state == BreakerState.OPEN:
            self.opened_at = now
            self.half_open_probes = 0
        elif new_state == BreakerState.HALF_OPEN:
            self.half_open_probes = 0
        elif new_state == BreakerState.CLOSED:
            self.opened_at = None
            self.half_open_probes = 0
            self.outcomes.clear()

    def _prune(self, now: float) -> None:
        cutoff = now - self.config.window_seconds
        while self.outcomes and self.outcomes[0][0] < cutoff:
            self.outcomes.popleft()

    def allow(self) -> tuple[bool, str]:
        """Return (allowed, reason). Breaker rejection ≠ HTTP attempt."""
        with self._lock:
            now = time.monotonic()
            if self.state == BreakerState.CLOSED:
                return True, "closed"
            if self.state == BreakerState.OPEN:
                assert self.opened_at is not None
                if now - self.opened_at >= self.config.open_seconds:
                    self._transition(BreakerState.HALF_OPEN, now=now)
                else:
                    self.metrics.local_rejections += 1
                    return False, "open"
            if self.state == BreakerState.HALF_OPEN:
                if self.half_open_probes >= self.config.half_open_max_probes:
                    self.metrics.local_rejections += 1
                    return False, "half_open_limit"
                self.half_open_probes += 1
                self.metrics.probe_admissions += 1
                return True, "half_open_probe"
            return True, "closed"

    def record(
        self,
        *,
        success: bool,
        kind: str = "http",
    ) -> None:
        """Record an eligible outcome. kind=permanent is ignored for opening."""
        with self._lock:
            now = time.monotonic()
            if kind == "permanent":
                if self.state == BreakerState.HALF_OPEN and success:
                    self._transition(BreakerState.CLOSED, now=now)
                    self.metrics.probe_successes += 1
                return
            if kind == "timeout" and not self.config.timeout_is_failure:
                return
            if kind == "http_503" and not self.config.http_503_is_failure:
                return

            failure = not success
            self.outcomes.append((now, failure))
            self._prune(now)

            if self.state == BreakerState.HALF_OPEN:
                if success:
                    self.metrics.probe_successes += 1
                    self._transition(BreakerState.CLOSED, now=now)
                else:
                    self.metrics.probe_failures += 1
                    self._transition(BreakerState.OPEN, now=now)
                return

            if self.state == BreakerState.CLOSED:
                total = len(self.outcomes)
                if total < self.config.minimum_requests:
                    return
                failures = sum(1 for _, is_fail in self.outcomes if is_fail)
                rate = failures / total
                if rate >= self.config.failure_threshold:
                    self._transition(BreakerState.OPEN, now=now)

    def snapshot(self) -> dict[str, object]:
        with self._lock:
            return {
                "name": self.name,
                "state": self.state.value,
                "opened_at": self.opened_at,
                "half_open_probes": self.half_open_probes,
                "metrics": {
                    "closed_duration_s": round(self.metrics.closed_duration_s, 3),
                    "open_duration_s": round(self.metrics.open_duration_s, 3),
                    "half_open_duration_s": round(self.metrics.half_open_duration_s, 3),
                    "transitions": self.metrics.transitions,
                    "local_rejections": self.metrics.local_rejections,
                    "probe_admissions": self.metrics.probe_admissions,
                    "probe_successes": self.metrics.probe_successes,
                    "probe_failures": self.metrics.probe_failures,
                    "reopen_events": self.metrics.reopen_events,
                },
            }
