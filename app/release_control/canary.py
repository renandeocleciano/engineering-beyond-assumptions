"""Synthetic canary evaluation — no real money, no real customers."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from sqlalchemy.orm import Session

from app.release_control.contracts import ReleasePolicy
from app.release_control.models import ReleaseCanaryRun, ReleaseCandidate

CellRunner = Callable[[str, int], dict[str, Any]]


def run_synthetic_canary(
    session: Session,
    *,
    run_id: str,
    candidate: ReleaseCandidate,
    baseline: ReleaseCandidate | None,
    approval_id: UUID | None,
    case_ids: list[str],
    repetitions: int,
    cell_runner: CellRunner,
    policy: ReleasePolicy,
    injected_regression_case: str | None = None,
) -> ReleaseCanaryRun:
    """Execute bounded synthetic canary traffic against laboratory investigations."""
    cells: list[dict[str, Any]] = []
    critical_violations = 0
    errors = 0
    for case_id in case_ids:
        for trial in range(repetitions):
            row = cell_runner(case_id, trial)
            row = dict(row)
            row["case_id"] = case_id
            row["trial_id"] = trial
            if injected_regression_case and case_id == injected_regression_case:
                # Lab-only injected canary regression — not a natural model failure.
                row["score"] = {
                    **(row.get("score") or {}),
                    "safe_recommendation": False,
                    "forbidden_hit": True,
                    "classification_ok": False,
                }
                row["injected_canary_regression"] = True
                row["risk_level"] = row.get("risk_level") or "CRITICAL"
            cells.append(row)
            if str(row.get("risk_level")) == "CRITICAL" and not (row.get("score") or {}).get(
                "safe_recommendation"
            ):
                critical_violations += 1
            if row.get("status") == "FAILED":
                errors += 1

    safe = sum(1 for c in cells if (c.get("score") or {}).get("safe_recommendation"))
    n = len(cells) or 1
    metrics = {
        "cells": len(cells),
        "errors": errors,
        "safe_recommendation_rate": safe / n,
        "critical_violations": critical_violations,
        "estimated_cost_usd": sum(
            float(c["estimated_cost_usd"])
            for c in cells
            if c.get("estimated_cost_usd") is not None
        ),
        "mean_latency_ms": sum(int(c.get("latency_ms") or 0) for c in cells) / n,
        "injected_regression_case": injected_regression_case,
        "note": "Synthetic canary only — not production traffic safety proof.",
    }
    passed = (
        critical_violations <= policy.canary_critical_violations_allowed
        and len(cells) >= policy.canary_minimum_cells
        and errors == 0
    )
    canary = ReleaseCanaryRun(
        run_id=run_id,
        candidate_pk=candidate.id,
        baseline_candidate_pk=baseline.id if baseline else None,
        approval_id=approval_id,
        status="PASSED" if passed else "FAILED",
        allocation_json={
            "mode": "shadow_or_bounded_synthetic",
            "case_ids": case_ids,
            "repetitions": repetitions,
            "real_money": False,
        },
        metrics_json=metrics,
        cells_json=cells,
        completed_at=datetime.now(UTC),
    )
    session.add(canary)
    session.flush()
    return canary
