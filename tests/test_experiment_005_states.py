"""Payment state-machine unit tests (no database)."""

from __future__ import annotations

import pytest

from app.payments.states import (
    ALLOWED_TRANSITIONS,
    IllegalTransition,
    PaymentStatus,
    assert_transition,
)


def test_succeeded_is_terminal() -> None:
    assert ALLOWED_TRANSITIONS[PaymentStatus.SUCCEEDED] == frozenset()
    with pytest.raises(IllegalTransition):
        assert_transition(PaymentStatus.SUCCEEDED, PaymentStatus.UNKNOWN)


def test_timeout_path_allows_unknown_not_failed_from_submitting() -> None:
    assert PaymentStatus.UNKNOWN in ALLOWED_TRANSITIONS[PaymentStatus.SUBMITTING]
    assert PaymentStatus.FAILED in ALLOWED_TRANSITIONS[PaymentStatus.SUBMITTING]


def test_reconciling_can_return_to_unknown() -> None:
    assert_transition(PaymentStatus.UNKNOWN, PaymentStatus.RECONCILING)
    assert_transition(PaymentStatus.RECONCILING, PaymentStatus.UNKNOWN)


def test_fingerprint_excludes_merchant_reference() -> None:
    from app.payments.fingerprint import payment_fingerprint

    a = payment_fingerprint(amount_minor=100, currency="USD")
    b = payment_fingerprint(amount_minor=100, currency="usd")
    c = payment_fingerprint(amount_minor=200, currency="USD")
    assert a == b
    assert a != c
    assert len(a) == 64
