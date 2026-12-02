"""Versioned outbound provider-call instrumentation (schema v2).

Separates charge submissions, status lookups, timeouts, and call purpose.
Does not merge categories. Laboratory-only include_hidden lookups are tagged.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from threading import Lock
from typing import Any, Literal

CallKind = Literal["charge", "lookup"]
CallPurpose = Literal[
    "normal_submission",
    "blind_retry",
    "lookup_before_retry",
    "scheduled_reconciliation",
    "post_success_audit",
    "laboratory_inspection",
]

METRICS_SCHEMA_VERSION = 2


@dataclass
class ProviderCallRecord:
    kind: CallKind
    purpose: CallPurpose
    timed_out: bool
    ok: bool
    laboratory_include_hidden: bool = False


@dataclass
class ProviderCallMetrics:
    """Process-local accumulator; attach one instance per payment workflow/run."""

    schema_version: int = METRICS_SCHEMA_VERSION
    records: list[ProviderCallRecord] = field(default_factory=list)
    _lock: Lock = field(default_factory=Lock, repr=False)

    def record(
        self,
        *,
        kind: CallKind,
        purpose: CallPurpose,
        timed_out: bool,
        ok: bool,
        laboratory_include_hidden: bool = False,
    ) -> None:
        with self._lock:
            self.records.append(
                ProviderCallRecord(
                    kind=kind,
                    purpose=purpose,
                    timed_out=timed_out,
                    ok=ok,
                    laboratory_include_hidden=laboratory_include_hidden,
                )
            )

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            rows = list(self.records)
        by_purpose: Counter[str] = Counter()
        charge_submissions = 0
        status_lookups = 0
        lab_lookups = 0
        timeouts = 0
        for row in rows:
            by_purpose[f"{row.kind}:{row.purpose}"] += 1
            if row.kind == "charge":
                charge_submissions += 1
            elif row.kind == "lookup":
                status_lookups += 1
                if row.laboratory_include_hidden:
                    lab_lookups += 1
            if row.timed_out:
                timeouts += 1
        return {
            "metrics_schema_version": self.schema_version,
            "provider_charge_submissions": charge_submissions,
            "provider_status_lookups": status_lookups,
            "provider_timeouts": timeouts,
            "laboratory_include_hidden_lookups": lab_lookups,
            "by_purpose": dict(sorted(by_purpose.items())),
            "client_request_retries": 0,  # HTTP client retry loop (none in this stack)
            "records": [
                {
                    "kind": r.kind,
                    "purpose": r.purpose,
                    "timed_out": r.timed_out,
                    "ok": r.ok,
                    "laboratory_include_hidden": r.laboratory_include_hidden,
                }
                for r in rows
            ],
        }
