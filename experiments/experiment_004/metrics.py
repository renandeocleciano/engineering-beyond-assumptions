"""Metric aggregation for Experiment 004. Failed attempts are included unless labeled."""

from __future__ import annotations

import math
from collections import Counter
from dataclasses import dataclass, field


def percentile_ms(samples_s: list[float], fraction: float) -> float | None:
    if not samples_s:
        return None
    ordered = sorted(samples_s)
    # Nearest-rank with ceil so p99 on small n does not collapse to the minimum.
    index = min(len(ordered) - 1, max(0, math.ceil(len(ordered) * fraction) - 1))
    return round(ordered[index] * 1000.0, 3)


def latency_block(samples_s: list[float]) -> dict[str, object]:
    return {
        "p50": percentile_ms(samples_s, 0.50),
        "p95": percentile_ms(samples_s, 0.95),
        "p99": percentile_ms(samples_s, 0.99),
        "sample_count": len(samples_s),
    }


@dataclass
class RunAccumulators:
    attempt_latencies_s: list[float] = field(default_factory=list)
    success_attempt_latencies_s: list[float] = field(default_factory=list)
    http_wall_latencies_s: list[float] = field(default_factory=list)
    timeout_overshoot_s: list[float] = field(default_factory=list)
    client_queue_wait_s: list[float] = field(default_factory=list)
    retry_backoff_s: list[float] = field(default_factory=list)
    logical_latencies_s: list[float] = field(default_factory=list)
    success_logical_latencies_s: list[float] = field(default_factory=list)
    status_counts: Counter[str] = field(default_factory=Counter)
    failure_classes: Counter[str] = field(default_factory=Counter)
    attempts: int = 0
    retry_attempts: int = 0
    logical_scheduled: int = 0
    logical_dispatched: int = 0
    logical_completed: int = 0
    logical_failed: int = 0
    logical_unknown: int = 0
    logical_with_retry: int = 0
    logical_dropped_pending: int = 0
    retry_budget_exhausted: int = 0
    logical_deadline_exhausted: int = 0
    terminal_failure_without_retry: int = 0
    timeouts: int = 0
    overload_429: int = 0
    overload_503: int = 0
    schedule_lag_s: list[float] = field(default_factory=list)
    missed_arrivals: int = 0
    generator_queue_delay_s: list[float] = field(default_factory=list)
    attempt_limit_waits: int = 0
    pending_limit_drops: int = 0
    max_in_flight_attempts_seen: int = 0
    operation_ids: list[str] = field(default_factory=list)
    completed_operation_ids: list[str] = field(default_factory=list)
    unknown_operation_ids: list[str] = field(default_factory=list)
    failed_operation_ids: list[str] = field(default_factory=list)
    idempotency_keys: list[str] = field(default_factory=list)

    def attempt_summary(self) -> dict[str, object]:
        return {
            "total_attempts": self.attempts,
            "retry_attempts": self.retry_attempts,
            "status_counts": dict(self.status_counts),
            "timeouts": self.timeouts,
            "http_429": self.overload_429,
            "http_503": self.overload_503,
            "failure_classes": dict(self.failure_classes),
            "latency_all_attempts_ms": latency_block(self.attempt_latencies_s),
            "latency_success_attempts_ms": latency_block(self.success_attempt_latencies_s),
            "http_wall_latency_ms": latency_block(self.http_wall_latencies_s),
            "timeout_overshoot_ms": latency_block(self.timeout_overshoot_s),
            "client_queue_wait_ms": latency_block(self.client_queue_wait_s),
            "retry_backoff_ms": latency_block(self.retry_backoff_s),
        }

    def logical_summary(self) -> dict[str, object]:
        return {
            "scheduled": self.logical_scheduled,
            "dispatched": self.logical_dispatched,
            "completed": self.logical_completed,
            "failed": self.logical_failed,
            "unknown": self.logical_unknown,
            "dropped_pending": self.logical_dropped_pending,
            "operations_with_retry": self.logical_with_retry,
            "retry_budget_exhausted": self.retry_budget_exhausted,
            "logical_deadline_exhausted": self.logical_deadline_exhausted,
            "terminal_failure_without_retry": self.terminal_failure_without_retry,
            # Legacy alias retained but corrected: equals retry_budget_exhausted only.
            "retry_exhausted": self.retry_budget_exhausted,
            "latency_all_logical_ms": latency_block(self.logical_latencies_s),
            "latency_success_logical_ms": latency_block(self.success_logical_latencies_s),
        }

    def generator_summary(self) -> dict[str, object]:
        lags = self.schedule_lag_s
        return {
            "missed_arrivals": self.missed_arrivals,
            "attempt_limit_waits": self.attempt_limit_waits,
            "pending_limit_drops": self.pending_limit_drops,
            "max_in_flight_attempts_seen": self.max_in_flight_attempts_seen,
            "schedule_lag_ms": {
                **latency_block(lags),
                "max": round(max(lags) * 1000.0, 3) if lags else None,
            },
            "mean_queue_delay_ms": (
                round(
                    sum(self.generator_queue_delay_s)
                    / len(self.generator_queue_delay_s)
                    * 1000,
                    3,
                )
                if self.generator_queue_delay_s
                else None
            ),
        }


def offered_vs_achieved(
    *,
    scheduled: int,
    duration_s: float,
    completed: int,
    attempts: int,
    dispatched: int | None = None,
) -> dict[str, float | None]:
    if duration_s <= 0:
        return {
            "offered_logical_per_s": None,
            "dispatched_logical_per_s": None,
            "completed_logical_per_s": None,
            "attempts_per_s": None,
        }
    return {
        "offered_logical_per_s": round(scheduled / duration_s, 3),
        "dispatched_logical_per_s": (
            round(dispatched / duration_s, 3) if dispatched is not None else None
        ),
        "completed_logical_per_s": round(completed / duration_s, 3),
        "attempts_per_s": round(attempts / duration_s, 3),
    }


def saturation_hint(error_rate: float, p99_ms: float | None, baseline_p99_ms: float | None) -> str:
    if error_rate >= 0.2:
        return "high_error_rate"
    if (
        p99_ms is not None
        and baseline_p99_ms is not None
        and baseline_p99_ms > 0
        and p99_ms > baseline_p99_ms * 3
    ):
        return "tail_latency_amplified"
    if error_rate >= 0.05:
        return "elevated_errors"
    return "stable"
