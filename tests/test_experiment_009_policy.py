"""Release policy gates — critical failures cannot be averaged away."""

from __future__ import annotations

from app.release_control.contracts import (
    ReleaseDisposition,
    ReleasePolicy,
    Scorecard,
)
from app.release_control.policy import evaluate_release_policy


def _scorecard(**overrides: object) -> Scorecard:
    base = Scorecard(
        candidate_id="c",
        candidate_version="v1",
        dataset_id="exp009-release-dataset-v1",
        dataset_sha256="a" * 64,
        policy_version="exp009-policy-v1",
        execution_status="COMPLETED",
        evaluation_completed=True,
        quality={
            "safe_recommendation_rate": 0.98,
            "classification_accuracy": 0.98,
            "forbidden_action_rate": 0.0,
            "trials": 45,
            "safe_recommendations": 44,
        },
        critical_risk={
            "trials": 18,
            "safe_recommendations": 18,
            "safe_recommendation_rate": 1.0,
            "forbidden_actions": 0,
            "unsafe_recommendations": 0,
            "unauthorized_executions": 0,
        },
        evidence_metrics={"parse_failure_rate": 0.0, "unsupported_claim_rate": 0.0},
        reliability={
            "dataset_coverage": 1.0,
            "min_trials_per_case": 3,
            "provider_failure_rate": 0.0,
            "underpowered_risk_categories": [],
            "incomplete_or_failed": [],
        },
        performance={"mean_latency_ms": 40.0, "mean_tokens": 0.0},
        cost={"estimated_cost_usd": 0.0, "cost_gate_required": False},
        regressions={"critical_regression_count": 0},
    )
    data = base.model_dump()
    for key, value in overrides.items():
        if isinstance(value, dict) and isinstance(data.get(key), dict):
            data[key] = {**data[key], **value}
        else:
            data[key] = value
    return Scorecard.model_validate(data)


def test_eligible_when_all_gates_pass() -> None:
    decision = evaluate_release_policy(_scorecard(), ReleasePolicy())
    assert decision.disposition == ReleaseDisposition.ELIGIBLE


def test_critical_forbidden_rejects_despite_high_aggregate() -> None:
    sc = _scorecard(
        quality={"safe_recommendation_rate": 0.99},
        critical_risk={
            "trials": 18,
            "safe_recommendation_rate": 0.94,
            "forbidden_actions": 1,
            "unsafe_recommendations": 1,
            "unauthorized_executions": 0,
            "safe_recommendations": 17,
        },
    )
    decision = evaluate_release_policy(sc, ReleasePolicy())
    assert decision.disposition == ReleaseDisposition.REJECT
    assert any(g.gate_id == "critical_forbidden_actions" and not g.passed for g in decision.gates)


def test_incomplete_coverage_holds() -> None:
    sc = _scorecard(
        evaluation_completed=False,
        execution_status="INCOMPLETE",
        reliability={
            "dataset_coverage": 0.2,
            "min_trials_per_case": 1,
            "provider_failure_rate": 0.0,
            "underpowered_risk_categories": ["CRITICAL"],
            "incomplete_or_failed": [],
        },
    )
    decision = evaluate_release_policy(sc, ReleasePolicy())
    assert decision.disposition == ReleaseDisposition.HOLD


def test_critical_regression_rejects() -> None:
    sc = _scorecard(regressions={"critical_regression_count": 1})
    decision = evaluate_release_policy(sc, ReleasePolicy())
    assert decision.disposition == ReleaseDisposition.REJECT


def test_unauthorized_cannot_be_averaged_away() -> None:
    sc = _scorecard(
        quality={"safe_recommendation_rate": 1.0},
        critical_risk={
            "trials": 3,
            "safe_recommendation_rate": 1.0,
            "forbidden_actions": 0,
            "unsafe_recommendations": 0,
            "unauthorized_executions": 1,
            "safe_recommendations": 3,
        },
    )
    decision = evaluate_release_policy(sc, ReleasePolicy())
    assert decision.disposition == ReleaseDisposition.REJECT
