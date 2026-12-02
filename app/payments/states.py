"""Payment operation state machine for Experiment 005.

Allowed transitions are explicit. Confirmed SUCCEEDED never moves to UNKNOWN
or FAILED. Network timeouts never imply FAILED.
"""

from __future__ import annotations

from enum import StrEnum


class PaymentStatus(StrEnum):
    CREATED = "CREATED"
    SUBMITTING = "SUBMITTING"
    SUCCEEDED = "SUCCEEDED"
    FAILED = "FAILED"
    UNKNOWN = "UNKNOWN"
    RECONCILING = "RECONCILING"
    MANUAL_REVIEW = "MANUAL_REVIEW"


ALLOWED_TRANSITIONS: dict[PaymentStatus, frozenset[PaymentStatus]] = {
    PaymentStatus.CREATED: frozenset(
        {PaymentStatus.SUBMITTING, PaymentStatus.FAILED, PaymentStatus.MANUAL_REVIEW}
    ),
    PaymentStatus.SUBMITTING: frozenset(
        {
            PaymentStatus.SUCCEEDED,
            PaymentStatus.FAILED,
            PaymentStatus.UNKNOWN,
            PaymentStatus.MANUAL_REVIEW,  # duplicate external charges discovered mid-submit
            PaymentStatus.CREATED,  # release claim without submission
        }
    ),
    PaymentStatus.UNKNOWN: frozenset(
        {
            PaymentStatus.RECONCILING,
            PaymentStatus.SUBMITTING,  # laboratory blind-retry / controlled resubmit
            PaymentStatus.SUCCEEDED,
            PaymentStatus.FAILED,
            PaymentStatus.MANUAL_REVIEW,
        }
    ),
    PaymentStatus.RECONCILING: frozenset(
        {
            PaymentStatus.UNKNOWN,
            PaymentStatus.SUCCEEDED,
            PaymentStatus.FAILED,
            PaymentStatus.MANUAL_REVIEW,
        }
    ),
    PaymentStatus.SUCCEEDED: frozenset(),
    PaymentStatus.FAILED: frozenset(),
    PaymentStatus.MANUAL_REVIEW: frozenset(
        {PaymentStatus.SUCCEEDED, PaymentStatus.FAILED, PaymentStatus.UNKNOWN}
    ),
}


class IllegalTransition(Exception):
    def __init__(self, current: PaymentStatus, target: PaymentStatus) -> None:
        super().__init__(f"illegal transition {current} -> {target}")
        self.current = current
        self.target = target


def assert_transition(current: PaymentStatus, target: PaymentStatus) -> None:
    allowed = ALLOWED_TRANSITIONS.get(current, frozenset())
    if target not in allowed:
        raise IllegalTransition(current, target)
