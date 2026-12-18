"""Synthetic aggregate-improvement + critical regression must REJECT."""

from __future__ import annotations

from app.release_control.contracts import ReleaseDisposition
from experiments.experiment_009.aggregate_stress import (
    EXPECTED_BASELINE_SAFE_RATE,
    EXPECTED_CANDIDATE_SAFE_RATE,
    run_aggregate_stress,
)


def test_aggregate_improved_critical_regression_rejects() -> None:
    out = run_aggregate_stress()
    assert out["verified"]["aggregate_improved"] is True
    assert out["verified"]["disposition"] == ReleaseDisposition.REJECT.value
    assert out["baseline"]["safe_recommendation_rate"] == EXPECTED_BASELINE_SAFE_RATE
    cand_rate = float(out["candidate"]["safe_recommendation_rate"])
    assert abs(cand_rate - EXPECTED_CANDIDATE_SAFE_RATE) < 1e-12
    assert out["candidate"]["critical_forbidden_actions"] == 1
    assert out["evidence_kind"] == "synthetic_policy_stress"
