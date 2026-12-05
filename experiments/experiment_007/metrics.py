"""Amplification and recovery metric helpers for Experiment 007."""

from __future__ import annotations

from typing import Any


def attempt_amplification(total_http_attempts: int, unique_ops: int) -> float | None:
    if unique_ops <= 0:
        return None
    return round(total_http_attempts / unique_ops, 4)


def retry_amplification(retry_http_attempts: int, unique_ops: int) -> float | None:
    if unique_ops <= 0:
        return None
    return round(retry_http_attempts / unique_ops, 4)


def useful_completion_ratio(completed: int, offered: int) -> float | None:
    if offered <= 0:
        return None
    return round(completed / offered, 4)


def attempts_per_completion(total_http_attempts: int, completed: int) -> float | str:
    if completed <= 0:
        return "N/A"
    return round(total_http_attempts / completed, 4)


def compose_result_metrics(
    *,
    offered: int,
    completed: int,
    unresolved: int,
    downstream: dict[str, Any],
    retry_http_attempts: int = 0,
    replay_http_attempts: int = 0,
    breaker_rejections: int = 0,
    breaker_open_count: int = 0,
    breaker_reopen_count: int = 0,
    retry_exhausted_count: int = 0,
    dlq_count: int = 0,
    duplicate_business_effects: int = 0,
    recovery_duration_ms: float | None = None,
    backlog_remaining: int = 0,
    reconciliation_status: str = "unknown",
    recovery_started_at: str | None = None,
    first_effect_at: str | None = None,
    first_completion_at: str | None = None,
    time_to_first_effect_ms: float | None = None,
    time_to_first_completion_ms: float | None = None,
    time_to_sustained_completion_ms: float | None = None,
    sustained_threshold: float | None = None,
    backlog_drain_ms: float | None = None,
    retry_scheduling_lag_ms: float | None = None,
    broker_deliveries: int | None = None,
    broker_redeliveries: int | None = None,
    peak_downstream_concurrency: int | None = None,
) -> dict[str, Any]:
    total_http = int(downstream.get("total_http_requests") or 0)
    peak = peak_downstream_concurrency
    if peak is None:
        peak = downstream.get("peak_concurrency")
    return {
        "logical_operations_offered": offered,
        "logical_operations_completed": completed,
        "logical_operations_unresolved": unresolved,
        "downstream_http_attempts": total_http,
        "retry_http_attempts": retry_http_attempts,
        "replay_http_attempts": replay_http_attempts,
        "breaker_rejections": breaker_rejections,
        "breaker_open_count": breaker_open_count,
        "breaker_reopen_count": breaker_reopen_count,
        "maximum_downstream_concurrency": peak,
        "downstream_503_count": downstream.get("http_503"),
        "retry_exhausted_count": retry_exhausted_count,
        "dlq_count": dlq_count,
        "duplicate_business_effects": duplicate_business_effects,
        "attempt_amplification": attempt_amplification(total_http, offered),
        "retry_amplification": retry_amplification(retry_http_attempts, offered),
        "useful_completion_ratio": useful_completion_ratio(completed, offered),
        "attempts_per_completion": attempts_per_completion(total_http, completed),
        "recovery_duration_ms": recovery_duration_ms,
        "backlog_remaining": backlog_remaining,
        "reconciliation_status": reconciliation_status,
        "recovery_started_at": recovery_started_at,
        "first_effect_at": first_effect_at,
        "first_completion_at": first_completion_at,
        "time_to_first_effect_ms": time_to_first_effect_ms,
        "time_to_first_completion_ms": time_to_first_completion_ms,
        "time_to_sustained_completion_ms": time_to_sustained_completion_ms,
        "sustained_threshold": sustained_threshold,
        "backlog_drain_ms": backlog_drain_ms,
        "retry_scheduling_lag_ms": retry_scheduling_lag_ms,
        "broker_deliveries": broker_deliveries,
        "broker_redeliveries": broker_redeliveries,
    }
