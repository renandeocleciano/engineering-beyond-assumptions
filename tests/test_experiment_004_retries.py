"""Unit tests for Experiment 004 retry classification and backoff."""

from __future__ import annotations

import random

from experiments.experiment_004.retries import (
    POLICIES,
    FailureClass,
    backoff_delay_ms,
    classify_attempt,
    is_retryable,
)


def test_classify_retryable_and_permanent() -> None:
    assert classify_attempt(status_code=201, timed_out=False, error=None) is FailureClass.SUCCESS
    assert (
        classify_attempt(status_code=None, timed_out=True, error=None)
        is FailureClass.RETRYABLE_TIMEOUT
    )
    assert (
        classify_attempt(status_code=429, timed_out=False, error=None)
        is FailureClass.RETRYABLE_OVERLOAD
    )
    assert (
        classify_attempt(status_code=503, timed_out=False, error=None)
        is FailureClass.RETRYABLE_OVERLOAD
    )
    assert (
        classify_attempt(status_code=409, timed_out=False, error=None)
        is FailureClass.NON_RETRYABLE
    )
    assert (
        classify_attempt(status_code=422, timed_out=False, error=None)
        is FailureClass.NON_RETRYABLE
    )
    assert is_retryable(FailureClass.RETRYABLE_TIMEOUT)
    assert not is_retryable(FailureClass.NON_RETRYABLE)


def test_full_jitter_is_seedable() -> None:
    policy = POLICIES["full_jitter"]
    a = [backoff_delay_ms(policy, attempt_index=2, rng=random.Random(7)) for _ in range(5)]
    b = [backoff_delay_ms(policy, attempt_index=2, rng=random.Random(7)) for _ in range(5)]
    assert a == b
    assert all(0 <= item <= policy.cap_delay_ms for item in a)


def test_retry_after_honored_within_cap() -> None:
    policy = POLICIES["full_jitter"]
    delay = backoff_delay_ms(
        policy, attempt_index=0, rng=random.Random(1), retry_after_s=0.05
    )
    assert delay == 50.0


def test_deadline_policy_has_finite_budget() -> None:
    policy = POLICIES["deadline"]
    assert policy.logical_deadline_ms is not None
    assert policy.max_attempts >= 1
