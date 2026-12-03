"""Experiment 006 metrics helpers."""

from __future__ import annotations

import math
from dataclasses import dataclass, field


def percentile_ms(samples_ms: list[float], fraction: float) -> float | None:
    if not samples_ms:
        return None
    ordered = sorted(samples_ms)
    index = min(len(ordered) - 1, max(0, math.ceil(len(ordered) * fraction) - 1))
    return round(ordered[index], 3)


@dataclass
class Exp006Metrics:
    business_transitions_committed: int = 0
    outbox_events_committed: int = 0
    publish_attempts: int = 0
    publisher_confirms: int = 0
    unique_events_delivered: int = 0
    total_deliveries: int = 0
    redeliveries: int = 0
    consumer_effects_committed: int = 0
    duplicate_business_effects: int = 0
    unresolved_events: int = 0
    dlq_messages: int = 0
    end_to_end_latency_ms: list[float] = field(default_factory=list)
    financial_invariant_violations: int = 0

    def snapshot(self) -> dict[str, object]:
        return {
            "business_transitions_committed": self.business_transitions_committed,
            "outbox_events_committed": self.outbox_events_committed,
            "publish_attempts": self.publish_attempts,
            "publisher_confirms": self.publisher_confirms,
            "unique_events_delivered": self.unique_events_delivered,
            "total_deliveries": self.total_deliveries,
            "redeliveries": self.redeliveries,
            "consumer_effects_committed": self.consumer_effects_committed,
            "duplicate_business_effects": self.duplicate_business_effects,
            "unresolved_events": self.unresolved_events,
            "dlq_messages": self.dlq_messages,
            "end_to_end_latency_ms": {
                "p50": percentile_ms(self.end_to_end_latency_ms, 0.50),
                "p95": percentile_ms(self.end_to_end_latency_ms, 0.95),
                "p99": percentile_ms(self.end_to_end_latency_ms, 0.99),
                "sample_count": len(self.end_to_end_latency_ms),
            },
            "financial_invariant_violations": self.financial_invariant_violations,
        }
