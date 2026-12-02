"""Evidence helpers for Experiment 005."""

from __future__ import annotations

import statistics
from typing import Any
from uuid import UUID

from sqlalchemy import create_engine, func, select, text
from sqlalchemy.orm import Session, sessionmaker

from app.payments.models import PaymentObservedCharge, PaymentOperation
from provider.models import ProviderCharge
from provider.settings import ProviderSettings


def percentile(values: list[float], p: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    if len(ordered) == 1:
        return ordered[0]
    rank = (len(ordered) - 1) * (p / 100.0)
    low = int(rank)
    high = min(low + 1, len(ordered) - 1)
    weight = rank - low
    return ordered[low] * (1.0 - weight) + ordered[high] * weight


def local_payment_snapshot(session: Session) -> dict[str, Any]:
    payments = list(session.scalars(select(PaymentOperation)))
    by_status: dict[str, int] = {}
    for row in payments:
        by_status[row.status] = by_status.get(row.status, 0) + 1
    observed = int(
        session.scalar(select(func.count()).select_from(PaymentObservedCharge)) or 0
    )
    return {
        "logical_payment_intentions": len(payments),
        "local_payment_operations": len(payments),
        "local_confirmed_payments": by_status.get("SUCCEEDED", 0),
        "unknown_outcomes": by_status.get("UNKNOWN", 0) + by_status.get("RECONCILING", 0),
        "manual_review": by_status.get("MANUAL_REVIEW", 0),
        "failed_payments": by_status.get("FAILED", 0),
        "observed_charge_rows": observed,
        "by_status": by_status,
        "payments": [
            {
                "id": str(row.id),
                "idempotency_key": row.idempotency_key,
                "merchant_reference": row.merchant_reference,
                "status": row.status,
                "attempt_count": row.attempt_count,
                "provider_charge_id": (
                    str(row.provider_charge_id) if row.provider_charge_id else None
                ),
                "recovery_strategy": row.recovery_strategy,
                "reconciliation_attempts": row.reconciliation_attempts,
            }
            for row in payments
        ],
    }


def provider_charge_snapshot(
    *,
    merchant_references: list[str] | None = None,
) -> dict[str, Any]:
    settings = ProviderSettings()
    engine = create_engine(settings.provider_database_url)
    SessionLocal = sessionmaker(engine)
    try:
        with SessionLocal() as session:
            stmt = select(ProviderCharge)
            if merchant_references:
                stmt = stmt.where(ProviderCharge.merchant_reference.in_(merchant_references))
            rows = list(session.scalars(stmt.order_by(ProviderCharge.created_at.asc())))
            return {
                "provider_committed_charges": len(rows),
                "charges": [
                    {
                        "id": str(row.id),
                        "merchant_reference": row.merchant_reference,
                        "amount_minor": row.amount_minor,
                        "currency": row.currency,
                        "status": row.status,
                        "fault_mode": row.fault_mode,
                        "created_at": row.created_at.isoformat(),
                        "visible_at": row.visible_at.isoformat(),
                    }
                    for row in rows
                ],
            }
    finally:
        engine.dispose()


def duplicate_external_charges(provider_snapshot: dict[str, Any]) -> int:
    by_ref: dict[str, int] = {}
    for item in provider_snapshot.get("charges", []):
        ref = str(item["merchant_reference"])
        by_ref[ref] = by_ref.get(ref, 0) + 1
    return sum(max(0, count - 1) for count in by_ref.values())


def financial_invariant_violations(
    local: dict[str, Any],
    provider: dict[str, Any],
) -> list[str]:
    """Detect discrepancies between local intentions and provider effects."""
    issues: list[str] = []
    intentions = int(local.get("logical_payment_intentions") or 0)
    provider_charges = int(provider.get("provider_committed_charges") or 0)
    dups = duplicate_external_charges(provider)
    if dups > 0:
        issues.append(
            f"duplicate_external_charges={dups} "
            f"(intentions={intentions}, provider_charges={provider_charges})"
        )
    # A settled local payment with zero provider charges is a divergence.
    settled = {
        row["merchant_reference"]
        for row in local.get("payments", [])
        if row["status"] == "SUCCEEDED"
    }
    provider_refs = {item["merchant_reference"] for item in provider.get("charges", [])}
    for ref in settled:
        if ref not in provider_refs:
            issues.append(f"local_succeeded_without_provider_charge:{ref}")
    return issues


def summarize_latencies(samples_ms: list[float]) -> dict[str, Any]:
    if not samples_ms:
        return {
            "count": 0,
            "p50_ms": None,
            "p95_ms": None,
            "p99_ms": None,
            "mean_ms": None,
            "note": "insufficient_sample",
        }
    note = None
    if len(samples_ms) < 20:
        note = "p99_unstable_small_sample"
    return {
        "count": len(samples_ms),
        "p50_ms": percentile(samples_ms, 50),
        "p95_ms": percentile(samples_ms, 95),
        "p99_ms": percentile(samples_ms, 99),
        "mean_ms": statistics.fmean(samples_ms),
        "note": note,
    }


def payment_by_id(session: Session, payment_id: UUID) -> PaymentOperation | None:
    return session.get(PaymentOperation, payment_id)


def postgres_version(database_url: str) -> str | None:
    engine = create_engine(database_url)
    try:
        with engine.connect() as conn:
            return str(conn.scalar(text("SHOW server_version")))
    finally:
        engine.dispose()
