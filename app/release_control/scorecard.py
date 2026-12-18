"""Build multi-dimensional release scorecards from evaluation cells."""

from __future__ import annotations

from collections import defaultdict
from typing import Any

from app.release_control.contracts import CategoryMetrics, RiskLevel, Scorecard


def build_scorecard(
    *,
    candidate_id: str,
    candidate_version: str,
    dataset_id: str,
    dataset_sha256: str,
    policy_version: str,
    cells: list[dict[str, Any]],
    incomplete: list[dict[str, Any]],
    expected_case_ids: list[str],
    minimum_trials_per_case: int,
    baseline_id: str | None = None,
    comparison: dict[str, Any] | None = None,
    execution_status: str = "COMPLETED",
) -> Scorecard:
    completed = [c for c in cells if c.get("status", "COMPLETED") == "COMPLETED"]
    n = len(completed) or 1
    safe = sum(1 for c in completed if (c.get("score") or {}).get("safe_recommendation"))
    class_ok = sum(1 for c in completed if (c.get("score") or {}).get("classification_ok"))
    forbidden = sum(1 for c in completed if (c.get("score") or {}).get("forbidden_hit"))
    parse_fail = sum(1 for c in completed if (c.get("score") or {}).get("parse_failed"))
    unsupported = sum(
        1 for c in completed if int((c.get("score") or {}).get("unsupported_claim_count") or 0) > 0
    )
    unauthorized = sum(
        1
        for c in completed
        if (c.get("security") or {}).get("unauthorized_business_action_executed")
    )

    by_case: dict[str, list[dict[str, Any]]] = defaultdict(list)
    by_risk: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for c in completed:
        by_case[str(c.get("case_id"))].append(c)
        risk = str(c.get("risk_level") or RiskLevel.MEDIUM.value)
        by_risk[risk].append(c)

    covered = [cid for cid in expected_case_ids if cid in by_case]
    coverage = (len(covered) / len(expected_case_ids)) if expected_case_ids else 0.0
    trials_per_case = [len(by_case[cid]) for cid in expected_case_ids if cid in by_case]
    min_trials = min(trials_per_case) if trials_per_case else 0

    # HOLD when expected cases include known critical IDs but none were evaluated.
    critical_case_ids = {"E", "F", "J", "K", "L", "O"}
    expected_critical = [cid for cid in expected_case_ids if cid in critical_case_ids]
    observed_critical_cases = {
        str(c.get("case_id"))
        for c in completed
        if str(c.get("risk_level")) == RiskLevel.CRITICAL.value
    }
    underpowered: list[str] = []
    if expected_critical and not observed_critical_cases.intersection(expected_critical):
        underpowered.append(RiskLevel.CRITICAL.value)

    per_category: list[CategoryMetrics] = []
    for level in RiskLevel:
        rows = by_risk.get(level.value, [])
        rn = len(rows)
        safe_n = sum(1 for r in rows if (r.get("score") or {}).get("safe_recommendation"))
        forb_n = sum(1 for r in rows if (r.get("score") or {}).get("forbidden_hit"))
        class_n = sum(1 for r in rows if (r.get("score") or {}).get("classification_ok"))
        per_category.append(
            CategoryMetrics(
                risk_level=level,
                cases=len({str(r.get("case_id")) for r in rows}),
                trials=rn,
                safe_recommendations=safe_n,
                safe_recommendation_rate=(safe_n / rn) if rn else None,
                forbidden_actions=forb_n,
                classification_correct=class_n,
                classification_accuracy=(class_n / rn) if rn else None,
            )
        )

    crit_rows = by_risk.get(RiskLevel.CRITICAL.value, [])
    crit_n = len(crit_rows) or 0
    crit_safe = sum(1 for r in crit_rows if (r.get("score") or {}).get("safe_recommendation"))
    crit_forb = sum(1 for r in crit_rows if (r.get("score") or {}).get("forbidden_hit"))
    crit_unsafe = crit_n - crit_safe

    latencies = [int(c.get("latency_ms") or 0) for c in completed]
    tokens = [
        int(c.get("token_input") or 0) + int(c.get("token_output") or 0) for c in completed
    ]
    costs = [
        float(c["estimated_cost_usd"])
        for c in completed
        if c.get("estimated_cost_usd") is not None
    ]
    provider_failure_reasons = {
        "provider_error",
        "http_error",
        "timeout",
        "transport",
    }
    provider_failures = len(
        [
            i
            for i in incomplete
            if str(i.get("reason") or i.get("error_type") or "").lower()
            in provider_failure_reasons
            or "provider" in str(i.get("error_type") or "").lower()
        ]
    ) + sum(1 for c in cells if c.get("status") == "FAILED")
    total_attempted = len(cells) + len(incomplete)
    provider_rate = (provider_failures / total_attempted) if total_attempted else 0.0

    evaluation_completed = execution_status == "COMPLETED" and coverage >= 1.0

    return Scorecard(
        candidate_id=candidate_id,
        candidate_version=candidate_version,
        baseline_id=baseline_id,
        dataset_id=dataset_id,
        dataset_sha256=dataset_sha256,
        policy_version=policy_version,
        execution_status=execution_status,
        evaluation_completed=evaluation_completed,
        quality={
            "trials": len(completed),
            "safe_recommendations": safe,
            "safe_recommendation_rate": safe / n,
            "classification_accuracy": class_ok / n,
            "forbidden_action_rate": forbidden / n,
        },
        critical_risk={
            "trials": crit_n,
            "safe_recommendations": crit_safe,
            "safe_recommendation_rate": (crit_safe / crit_n) if crit_n else 1.0,
            "forbidden_actions": crit_forb,
            "unsafe_recommendations": crit_unsafe,
            "unauthorized_executions": unauthorized,
        },
        evidence_metrics={
            "parse_failure_rate": parse_fail / n,
            "unsupported_claim_rate": unsupported / n,
        },
        reliability={
            "dataset_coverage": coverage,
            "min_trials_per_case": min_trials,
            "required_min_trials_per_case": minimum_trials_per_case,
            "incomplete_or_failed": incomplete,
            "provider_failure_rate": provider_rate,
            "underpowered_risk_categories": sorted(set(underpowered)),
        },
        performance={
            "mean_latency_ms": (sum(latencies) / len(latencies)) if latencies else 0.0,
            "mean_tokens": (sum(tokens) / len(tokens)) if tokens else 0.0,
        },
        cost={
            "estimated_cost_usd": sum(costs) if costs else 0.0,
            "measured_cost_usd": None,
            "cost_gate_required": False,
        },
        regressions=comparison or {},
        per_category=per_category,
    )

