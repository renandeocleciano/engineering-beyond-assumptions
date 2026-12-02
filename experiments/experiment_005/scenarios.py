"""Named Experiment 005 scenarios and matrix cells."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class ScenarioSpec:
    name: str
    strategy: str
    fault_mode: str
    provider_visibility_delay_ms: float = 0.0
    provider_fault_delay_ms: float = 300.0
    provider_enforce_idempotency: bool = False
    run_reconciliation: bool = False
    reconciliation_polls: int = 0
    reconciliation_sleep_ms: float = 50.0
    wait_visibility_ms: float = 0.0
    concurrent_clients: int = 1
    amount_minor: int = 1000
    currency: str = "USD"
    description: str = ""


# Spec section 18 scenarios + controlled matrix (section 19).
SCENARIOS: dict[str, ScenarioSpec] = {
    "happy_path": ScenarioSpec(
        name="happy_path",
        strategy="conservative",
        fault_mode="normal",
        description="One payment intent, one provider charge, local success.",
    ),
    "blind_retry_lost_response": ScenarioSpec(
        name="blind_retry_lost_response",
        strategy="blind_retry",
        fault_mode="lose_response",
        description="Lost response then unsafe blind retry → duplicate charge.",
    ),
    "lookup_before_retry": ScenarioSpec(
        name="lookup_before_retry",
        strategy="lookup_then_retry",
        fault_mode="lose_response",
        description="Lost response then status lookup recovers without new charge.",
    ),
    "delayed_visibility_unsafe": ScenarioSpec(
        name="delayed_visibility_unsafe",
        strategy="lookup_then_retry",
        fault_mode="lose_response_delayed_visibility",
        provider_visibility_delay_ms=400.0,
        description="NOT_FOUND during visibility delay then unsafe retry.",
    ),
    "delayed_visibility_conservative": ScenarioSpec(
        name="delayed_visibility_conservative",
        strategy="conservative",
        fault_mode="lose_response_delayed_visibility",
        provider_visibility_delay_ms=400.0,
        run_reconciliation=True,
        reconciliation_polls=12,
        reconciliation_sleep_ms=80.0,
        wait_visibility_ms=450.0,
        description="Keep UNKNOWN until visibility; reconcile without duplicate.",
    ),
    "concurrent_local_requests": ScenarioSpec(
        name="concurrent_local_requests",
        strategy="conservative",
        fault_mode="normal",
        concurrent_clients=8,
        description="Same idempotency key from concurrent clients.",
    ),
    "provider_failure_before_commit": ScenarioSpec(
        name="provider_failure_before_commit",
        strategy="conservative",
        fault_mode="fail_before_commit",
        description="Authoritative pre-commit failure → FAILED.",
    ),
    "provider_idempotent_control": ScenarioSpec(
        name="provider_idempotent_control",
        strategy="provider_idempotent",
        fault_mode="lose_response",
        provider_enforce_idempotency=True,
        run_reconciliation=True,
        reconciliation_polls=8,
        reconciliation_sleep_ms=50.0,
        description="Provider-enforced idempotency prevents duplicate on retry path.",
    ),
    "provider_unavailable_escalation": ScenarioSpec(
        name="provider_unavailable_escalation",
        strategy="conservative",
        fault_mode="lose_response",
        run_reconciliation=True,
        reconciliation_polls=6,
        reconciliation_sleep_ms=20.0,
        description="Bounded reconciliation then MANUAL_REVIEW when lookups fail.",
    ),
}


MATRIX_CELLS: list[ScenarioSpec] = [
    SCENARIOS["blind_retry_lost_response"],
    SCENARIOS["lookup_before_retry"],
    SCENARIOS["delayed_visibility_unsafe"],
    SCENARIOS["delayed_visibility_conservative"],
    SCENARIOS["provider_idempotent_control"],
]
