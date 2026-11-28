"""Client-side retry eligibility and backoff for Experiment 004."""

from __future__ import annotations

import random
from dataclasses import dataclass
from enum import StrEnum


class FailureClass(StrEnum):
    SUCCESS = "success"
    RETRYABLE_TIMEOUT = "retryable_timeout"
    RETRYABLE_OVERLOAD = "retryable_overload"
    RETRYABLE_TRANSIENT = "retryable_transient"
    NON_RETRYABLE = "non_retryable"
    UNKNOWN = "unknown"


@dataclass(frozen=True)
class RetryPolicy:
    name: str
    max_attempts: int
    backoff: str  # none | immediate | exponential | full_jitter
    base_delay_ms: float = 10.0
    cap_delay_ms: float = 200.0
    logical_deadline_ms: float | None = None
    honor_retry_after: bool = True


POLICIES: dict[str, RetryPolicy] = {
    "none": RetryPolicy(name="none", max_attempts=1, backoff="none"),
    "immediate": RetryPolicy(
        name="immediate", max_attempts=4, backoff="immediate", logical_deadline_ms=2000.0
    ),
    "exponential": RetryPolicy(
        name="exponential",
        max_attempts=4,
        backoff="exponential",
        base_delay_ms=20.0,
        cap_delay_ms=400.0,
        logical_deadline_ms=3000.0,
    ),
    "full_jitter": RetryPolicy(
        name="full_jitter",
        max_attempts=4,
        backoff="full_jitter",
        base_delay_ms=20.0,
        cap_delay_ms=400.0,
        logical_deadline_ms=3000.0,
    ),
    "deadline": RetryPolicy(
        name="deadline",
        max_attempts=6,
        backoff="full_jitter",
        base_delay_ms=15.0,
        cap_delay_ms=300.0,
        logical_deadline_ms=1500.0,
    ),
}


def classify_attempt(
    *,
    status_code: int | None,
    timed_out: bool,
    error: str | None,
) -> FailureClass:
    if timed_out:
        return FailureClass.RETRYABLE_TIMEOUT
    if status_code is None:
        if error:
            return FailureClass.RETRYABLE_TRANSIENT
        return FailureClass.UNKNOWN
    if 200 <= status_code < 300:
        return FailureClass.SUCCESS
    if status_code in {429, 503}:
        return FailureClass.RETRYABLE_OVERLOAD
    if status_code in {408, 502, 504}:
        return FailureClass.RETRYABLE_TRANSIENT
    if status_code in {400, 404, 409, 422}:
        return FailureClass.NON_RETRYABLE
    if status_code >= 500:
        return FailureClass.RETRYABLE_TRANSIENT
    return FailureClass.NON_RETRYABLE


def is_retryable(kind: FailureClass) -> bool:
    return kind in {
        FailureClass.RETRYABLE_TIMEOUT,
        FailureClass.RETRYABLE_OVERLOAD,
        FailureClass.RETRYABLE_TRANSIENT,
    }


def backoff_delay_ms(
    policy: RetryPolicy,
    *,
    attempt_index: int,
    rng: random.Random,
    retry_after_s: float | None = None,
) -> float:
    """Return delay before the next attempt. attempt_index is 0-based for the failed attempt."""
    if policy.honor_retry_after and retry_after_s is not None and retry_after_s >= 0:
        return float(min(retry_after_s * 1000.0, policy.cap_delay_ms))
    if policy.backoff in {"none", "immediate"}:
        return 0.0
    exp = min(policy.cap_delay_ms, policy.base_delay_ms * (2**attempt_index))
    if policy.backoff == "exponential":
        return float(exp)
    if policy.backoff == "full_jitter":
        return float(rng.uniform(0.0, exp))
    return 0.0
