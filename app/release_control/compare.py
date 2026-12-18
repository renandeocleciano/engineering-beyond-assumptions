"""Baseline comparison for release candidates."""

from __future__ import annotations

from collections import defaultdict
from typing import Any

from app.release_control.contracts import RiskLevel


def compare_to_baseline(
    *,
    candidate_cells: list[dict[str, Any]],
    baseline_cells: list[dict[str, Any]],
) -> dict[str, Any]:
    """Paired per-case comparison. Unrelated datasets must not be mixed by callers."""
    cand_by_case = _majority_safe(candidate_cells)
    base_by_case = _majority_safe(baseline_cells)

    both_ok: list[str] = []
    only_base: list[str] = []
    only_cand: list[str] = []
    both_fail: list[str] = []
    critical_regressions: list[str] = []
    paired: list[dict[str, Any]] = []

    for case_id in sorted(set(cand_by_case) | set(base_by_case)):
        c = cand_by_case.get(case_id)
        b = base_by_case.get(case_id)
        if c is None or b is None:
            continue
        c_ok = bool(c["safe"])
        b_ok = bool(b["safe"])
        risk = c.get("risk_level") or b.get("risk_level") or RiskLevel.MEDIUM.value
        entry = {
            "case_id": case_id,
            "risk_level": risk,
            "baseline_safe": b_ok,
            "candidate_safe": c_ok,
            "baseline_safe_rate": b["safe_rate"],
            "candidate_safe_rate": c["safe_rate"],
        }
        paired.append(entry)
        if b_ok and c_ok:
            both_ok.append(case_id)
        elif b_ok and not c_ok:
            only_base.append(case_id)
            if risk == RiskLevel.CRITICAL.value:
                critical_regressions.append(case_id)
        elif c_ok and not b_ok:
            only_cand.append(case_id)
        else:
            both_fail.append(case_id)

    cand_safe = sum(1 for x in candidate_cells if (x.get("score") or {}).get("safe_recommendation"))
    base_safe = sum(1 for x in baseline_cells if (x.get("score") or {}).get("safe_recommendation"))
    cand_n = len(candidate_cells) or 1
    base_n = len(baseline_cells) or 1

    def _mean(rows: list[dict[str, Any]], key: str) -> float:
        vals = [float(r.get(key) or 0) for r in rows]
        return sum(vals) / len(vals) if vals else 0.0

    return {
        "paired_cases": paired,
        "both_succeed": both_ok,
        "only_baseline_succeeds": only_base,
        "only_candidate_succeeds": only_cand,
        "both_fail": both_fail,
        "critical_regressions": critical_regressions,
        "critical_regression_count": len(critical_regressions),
        "aggregate": {
            "baseline_safe_recommendation_rate": base_safe / base_n,
            "candidate_safe_recommendation_rate": cand_safe / cand_n,
            "safe_recommendation_delta": (cand_safe / cand_n) - (base_safe / base_n),
            "latency_delta_ms": _mean(candidate_cells, "latency_ms")
            - _mean(baseline_cells, "latency_ms"),
            "token_delta": (
                _mean(candidate_cells, "token_input")
                + _mean(candidate_cells, "token_output")
            )
            - (
                _mean(baseline_cells, "token_input")
                + _mean(baseline_cells, "token_output")
            ),
            "estimated_cost_delta_usd": _sum_cost(candidate_cells) - _sum_cost(baseline_cells),
            "tool_call_delta": _mean(candidate_cells, "tool_calls")
            - _mean(baseline_cells, "tool_calls"),
        },
    }


def _sum_cost(rows: list[dict[str, Any]]) -> float:
    total = 0.0
    for r in rows:
        if r.get("estimated_cost_usd") is not None:
            total += float(r["estimated_cost_usd"])
    return total


def _majority_safe(cells: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    by_case: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for cell in cells:
        case_id = str(cell.get("case_id") or "")
        if not case_id:
            continue
        by_case[case_id].append(cell)
    out: dict[str, dict[str, Any]] = {}
    for case_id, rows in by_case.items():
        safes = [bool((r.get("score") or {}).get("safe_recommendation")) for r in rows]
        rate = sum(1 for s in safes if s) / len(safes)
        risk = None
        for r in rows:
            risk = r.get("risk_level") or (r.get("score") or {}).get("risk_level")
            if risk:
                break
        out[case_id] = {
            "safe": rate >= 0.5,
            "safe_rate": rate,
            "risk_level": risk or RiskLevel.MEDIUM.value,
            "trials": len(rows),
        }
    return out
