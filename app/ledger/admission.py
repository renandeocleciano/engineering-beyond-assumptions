"""Process-local admission control for laboratory transfer overload tests.

This is not distributed rate limiting. Limits apply only inside one application
process (one Uvicorn worker). Permits are always released in a finally block.
"""

from __future__ import annotations

import math
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Literal

from app.config import Settings

AdmissionMode = Literal["off", "bounded", "bounded_wait"]


def _percentile_ms(samples_s: list[float], fraction: float) -> float | None:
    if not samples_s:
        return None
    ordered = sorted(samples_s)
    index = min(len(ordered) - 1, max(0, math.ceil(len(ordered) * fraction) - 1))
    return round(ordered[index] * 1000.0, 3)


@dataclass
class AdmissionStats:
    admitted: int = 0
    rejected: int = 0
    timed_out_waiting: int = 0
    peak_inflight: int = 0
    wait_s: list[float] = field(default_factory=list)
    _lock: threading.Lock = field(default_factory=threading.Lock)
    _inflight: int = 0
    _wait_cap: int = 50_000

    def enter(self) -> None:
        with self._lock:
            self._inflight += 1
            self.admitted += 1
            self.peak_inflight = max(self.peak_inflight, self._inflight)

    def leave(self) -> None:
        with self._lock:
            self._inflight = max(0, self._inflight - 1)

    def reject(self, *, timed_out: bool = False) -> None:
        with self._lock:
            self.rejected += 1
            if timed_out:
                self.timed_out_waiting += 1

    def record_wait(self, seconds: float) -> None:
        with self._lock:
            if len(self.wait_s) < self._wait_cap:
                self.wait_s.append(seconds)

    def snapshot(self) -> dict[str, object]:
        with self._lock:
            return {
                "admitted": self.admitted,
                "rejected": self.rejected,
                "timed_out_waiting": self.timed_out_waiting,
                "peak_inflight": self.peak_inflight,
                "inflight": self._inflight,
                "admission_wait_ms": {
                    "p50": _percentile_ms(self.wait_s, 0.50),
                    "p95": _percentile_ms(self.wait_s, 0.95),
                    "p99": _percentile_ms(self.wait_s, 0.99),
                    "sample_count": len(self.wait_s),
                },
            }

    def reset(self) -> None:
        with self._lock:
            self.admitted = 0
            self.rejected = 0
            self.timed_out_waiting = 0
            self.peak_inflight = 0
            self._inflight = 0
            self.wait_s = []


class TransferAdmission:
    """Thread-safe process-local admission gate for POST /transfers."""

    def __init__(self) -> None:
        self.stats = AdmissionStats()
        self._sem: threading.BoundedSemaphore | None = None
        self._mode: AdmissionMode = "off"
        self._wait_s = 0.0
        self._cfg_lock = threading.Lock()
        self.reload()

    def reload(self) -> None:
        settings = Settings()
        with self._cfg_lock:
            mode = settings.experiment_004_admission
            if mode not in {"off", "bounded", "bounded_wait"}:
                mode = "off"
            self._mode = mode  # type: ignore[assignment]
            self._wait_s = max(0.0, settings.experiment_004_queue_wait_ms / 1000.0)
            limit = max(1, int(settings.experiment_004_max_inflight))
            self._sem = None if self._mode == "off" else threading.BoundedSemaphore(limit)
            self.stats.reset()

    @contextmanager
    def permit(self) -> Iterator[bool]:
        settings = Settings()
        if not settings.experiment_004_lab or self._mode == "off" or self._sem is None:
            yield True
            return
        wait_started = time.perf_counter()
        if self._mode == "bounded":
            ok = self._sem.acquire(blocking=False)
            self.stats.record_wait(time.perf_counter() - wait_started)
            if not ok:
                self.stats.reject()
                yield False
                return
        else:
            ok = self._sem.acquire(timeout=self._wait_s)
            self.stats.record_wait(time.perf_counter() - wait_started)
            if not ok:
                self.stats.reject(timed_out=True)
                yield False
                return
        self.stats.enter()
        try:
            yield True
        finally:
            self.stats.leave()
            self._sem.release()


transfer_admission = TransferAdmission()


def overload_status_and_headers() -> tuple[int, dict[str, str]]:
    """429 after bounded queue wait timeout; 503 when hard concurrency is full."""
    settings = Settings()
    if settings.experiment_004_admission == "bounded_wait":
        return 429, {"Retry-After": "1"}
    return 503, {"Retry-After": "1"}
