"""Authoritative downstream HTTP metrics (in-process laboratory counters)."""

from __future__ import annotations

import threading
from dataclasses import dataclass, field


@dataclass
class DownstreamMetrics:
    total_http_requests: int = 0
    accepted_requests: int = 0
    rejected_requests: int = 0
    committed_effects: int = 0
    duplicate_idempotent: int = 0
    conflict_responses: int = 0
    http_503: int = 0
    permanent_failures: int = 0
    timeouts_simulated: int = 0
    active_requests: int = 0
    peak_concurrency: int = 0
    latency_ms: list[float] = field(default_factory=list)
    phase: str = "healthy"
    capacity: int = 8
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def snapshot(self) -> dict[str, object]:
        with self._lock:
            return {
                "total_http_requests": self.total_http_requests,
                "accepted_requests": self.accepted_requests,
                "rejected_requests": self.rejected_requests,
                "committed_effects": self.committed_effects,
                "duplicate_idempotent": self.duplicate_idempotent,
                "conflict_responses": self.conflict_responses,
                "http_503": self.http_503,
                "permanent_failures": self.permanent_failures,
                "timeouts_simulated": self.timeouts_simulated,
                "active_requests": self.active_requests,
                "peak_concurrency": self.peak_concurrency,
                "phase": self.phase,
                "capacity": self.capacity,
                "latency_sample_count": len(self.latency_ms),
                "latency_ms_p50": _pct(self.latency_ms, 0.50),
                "latency_ms_p95": _pct(self.latency_ms, 0.95),
            }

    def reset(self) -> None:
        with self._lock:
            self.total_http_requests = 0
            self.accepted_requests = 0
            self.rejected_requests = 0
            self.committed_effects = 0
            self.duplicate_idempotent = 0
            self.conflict_responses = 0
            self.http_503 = 0
            self.permanent_failures = 0
            self.timeouts_simulated = 0
            self.active_requests = 0
            self.peak_concurrency = 0
            self.latency_ms = []

    def enter(self) -> None:
        with self._lock:
            self.total_http_requests += 1
            self.active_requests += 1
            self.peak_concurrency = max(self.peak_concurrency, self.active_requests)

    def leave(self, latency_ms: float) -> None:
        with self._lock:
            self.active_requests = max(0, self.active_requests - 1)
            if len(self.latency_ms) < 50_000:
                self.latency_ms.append(latency_ms)


def _pct(samples: list[float], fraction: float) -> float | None:
    if not samples:
        return None
    ordered = sorted(samples)
    index = min(len(ordered) - 1, max(0, int(len(ordered) * fraction + 0.999) - 1))
    return round(ordered[index], 3)


metrics = DownstreamMetrics()


class ConcurrencyGate:
    def __init__(self) -> None:
        self._sem: threading.Semaphore | None = None
        self._capacity = 0

    def configure(self, capacity: int) -> None:
        self._capacity = max(1, capacity)
        self._sem = threading.Semaphore(self._capacity)
        metrics.capacity = self._capacity

    def try_acquire(self, *, timeout_s: float = 0.0) -> bool:
        if self._sem is None:
            self.configure(metrics.capacity)
        assert self._sem is not None
        return self._sem.acquire(timeout=timeout_s)

    def release(self) -> None:
        if self._sem is not None:
            self._sem.release()


gate = ConcurrencyGate()
