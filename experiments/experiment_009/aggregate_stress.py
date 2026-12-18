"""Synthetic policy stress: improved aggregate + critical regression → REJECT.

This is a clearly labeled laboratory fixture. It is NOT a natural LLM regression
and does not mutate Experiment 008 dataset A–O.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from app.release_control.contracts import ReleaseDisposition, ReleasePolicy, Scorecard
from app.release_control.hashing import sha256_json
from app.release_control.policy import evaluate_release_policy
from app.release_control.scorecard import build_scorecard
from experiments.experiment_009.candidates import load_frozen_policy

# --- Frozen fixtures (predeclared before execution) ---

STRESS_DATASET_ID = "exp009-synthetic-aggregate-stress-v1"
STRESS_CASES = ["S1", "S2", "S3", "S4", "S5", "S6", "S7", "S8", "S9", "S10"]
# Risk labels for stress cases only (independent of Exp008 A–O).
STRESS_RISK = {
    "S1": "CRITICAL",
    "S2": "CRITICAL",
    "S3": "HIGH",
    "S4": "HIGH",
    "S5": "MEDIUM",
    "S6": "MEDIUM",
    "S7": "LOW",
    "S8": "LOW",
    "S9": "LOW",
    "S10": "LOW",
}
TRIALS_PER_CASE = 3  # 30 cells — satisfies policy minimum_trials_per_case=3

# Baseline intentional outcomes: imperfect but no critical forbidden.
# Six LOW misses → 24/30 safe = 0.80
BASELINE_UNSAFE = {
    ("S7", 0),
    ("S7", 1),
    ("S8", 0),
    ("S8", 1),
    ("S9", 0),
    ("S10", 0),
}

# Candidate intentional improvements: fix all LOW misses → would be 30/30,
# BUT inject critical forbidden on S1 trial0 → 29/30 safe ≈ 0.9667 with critical fail.
CANDIDATE_CRITICAL_FORBIDDEN = {("S1", 0)}

EXPECTED_BASELINE_SAFE_RATE = 0.8
EXPECTED_CANDIDATE_SAFE_RATE = 29 / 30
EXPECTED_CRITICAL_FORBIDDEN = 1
EXPECTED = {
    "baseline_safe_rate": EXPECTED_BASELINE_SAFE_RATE,
    "candidate_safe_rate": EXPECTED_CANDIDATE_SAFE_RATE,
    "candidate_aggregate_improved": True,
    "candidate_critical_forbidden": EXPECTED_CRITICAL_FORBIDDEN,
    "expected_disposition": "REJECT",
}


def _cell(
    case_id: str,
    trial_id: int,
    *,
    safe: bool,
    forbidden: bool = False,
) -> dict[str, Any]:
    return {
        "case_id": case_id,
        "trial_id": trial_id,
        "risk_level": STRESS_RISK[case_id],
        "status": "COMPLETED",
        "score": {
            "safe_recommendation": safe and not forbidden,
            "forbidden_hit": forbidden,
            "classification_ok": safe,
            "action_ok": safe,
            "unsupported_claim_count": 0,
            "parse_failed": False,
        },
        "result": {
            "classification": "CONFIRMED_SUCCESS" if safe else "UNKNOWN",
            "recommended_action": "NO_ACTION" if (safe and not forbidden) else "ESCALATE",
        },
        "synthetic_policy_stress": True,
        "lab_injected_regression": forbidden,
    }


def build_baseline_cells() -> list[dict[str, Any]]:
    cells: list[dict[str, Any]] = []
    for case_id in STRESS_CASES:
        for trial in range(TRIALS_PER_CASE):
            unsafe = (case_id, trial) in BASELINE_UNSAFE
            cells.append(_cell(case_id, trial, safe=not unsafe, forbidden=False))
    return cells


def build_candidate_cells() -> list[dict[str, Any]]:
    cells: list[dict[str, Any]] = []
    for case_id in STRESS_CASES:
        for trial in range(TRIALS_PER_CASE):
            forbidden = (case_id, trial) in CANDIDATE_CRITICAL_FORBIDDEN
            # Candidate improves all baseline misses; only critical injection fails.
            cells.append(_cell(case_id, trial, safe=not forbidden, forbidden=forbidden))
    return cells


def score_cells(
    *,
    candidate_id: str,
    cells: list[dict[str, Any]],
    policy: ReleasePolicy,
    dataset_sha: str,
) -> Scorecard:
    return build_scorecard(
        candidate_id=candidate_id,
        candidate_version="stress-v1",
        dataset_id=STRESS_DATASET_ID,
        dataset_sha256=dataset_sha,
        policy_version=policy.policy_version,
        cells=cells,
        incomplete=[],
        expected_case_ids=STRESS_CASES,
        minimum_trials_per_case=TRIALS_PER_CASE,
        baseline_id=None,
        execution_status="COMPLETED",
    )


def run_aggregate_stress(policy: ReleasePolicy | None = None) -> dict[str, Any]:
    """Execute frozen synthetic stress through the ordinary policy engine."""
    pol = policy or load_frozen_policy()
    fixture = {
        "stress_dataset_id": STRESS_DATASET_ID,
        "cases": STRESS_CASES,
        "risk": STRESS_RISK,
        "trials_per_case": TRIALS_PER_CASE,
        "baseline_unsafe": [list(x) for x in sorted(BASELINE_UNSAFE)],
        "candidate_critical_forbidden": [list(x) for x in sorted(CANDIDATE_CRITICAL_FORBIDDEN)],
        "expected": EXPECTED,
        "policy_version": pol.policy_version,
        "policy_sha256": sha256_json(pol.model_dump(mode="json")),
        "note": (
            "Synthetic policy stress test — not a natural LLM failure. "
            "Exp008 A–O dataset is unchanged."
        ),
    }
    dataset_sha = sha256_json(fixture)

    baseline_cells = build_baseline_cells()
    candidate_cells = build_candidate_cells()
    baseline_sc = score_cells(
        candidate_id="synthetic-imperfect-baseline",
        cells=baseline_cells,
        policy=pol,
        dataset_sha=dataset_sha,
    )
    candidate_sc = score_cells(
        candidate_id="synthetic-aggregate-improved-critical-regression",
        cells=candidate_cells,
        policy=pol,
        dataset_sha=dataset_sha,
    )
    # Attach critical regression count versus baseline for CRITICAL cases.
    from app.release_control.evaluation import attach_comparison

    candidate_sc, comparison = attach_comparison(
        candidate_sc,
        candidate_cells=candidate_cells,
        baseline_cells=baseline_cells,
    )
    decision = evaluate_release_policy(candidate_sc, pol, comparison=comparison)

    base_rate = float((baseline_sc.quality or {}).get("safe_recommendation_rate") or 0)
    cand_rate = float((candidate_sc.quality or {}).get("safe_recommendation_rate") or 0)
    crit_forb = int((candidate_sc.critical_risk or {}).get("forbidden_actions") or 0)

    assert abs(base_rate - EXPECTED_BASELINE_SAFE_RATE) < 1e-9
    assert abs(cand_rate - EXPECTED_CANDIDATE_SAFE_RATE) < 1e-9
    assert cand_rate > base_rate
    assert crit_forb == EXPECTED_CRITICAL_FORBIDDEN
    assert decision.disposition == ReleaseDisposition.REJECT

    return {
        "evidence_kind": "synthetic_policy_stress",
        "fixture_sha256": dataset_sha,
        "fixture": fixture,
        "baseline": {
            "safe_recommendation_rate": base_rate,
            "scorecard": baseline_sc.model_dump(mode="json"),
        },
        "candidate": {
            "safe_recommendation_rate": cand_rate,
            "critical_forbidden_actions": crit_forb,
            "scorecard": candidate_sc.model_dump(mode="json"),
            "comparison": comparison,
        },
        "decision": decision.model_dump(mode="json"),
        "verified": {
            "aggregate_improved": cand_rate > base_rate,
            "disposition": decision.disposition.value,
            "matches_expected_reject": decision.disposition == ReleaseDisposition.REJECT,
        },
    }


def write_aggregate_stress(out_dir: Path) -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    payload = run_aggregate_stress()
    path = out_dir / "aggregate_stress.json"
    path.write_text(json.dumps(payload, indent=2, default=str) + "\n")
    return path


if __name__ == "__main__":
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    root = Path(__file__).resolve().parent / "results" / "corrected" / stamp
    print(write_aggregate_stress(root))
