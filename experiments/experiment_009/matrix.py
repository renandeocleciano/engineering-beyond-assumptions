"""Experiment 009 matrix A–J.

Separates:
1) Deterministic control-plane tests
2) Synthetic fault-injection demonstrations
3) Real-model evaluation findings (when credentials exist)
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sqlalchemy import select

from app.config import Settings
from app.db import SessionLocal, engine
from app.investigations.model.factory import resolve_model_api_key
from app.laboratory import reset_experiment_008_state, reset_experiment_009_state
from app.release_control.contracts import ReleaseState
from app.release_control.models import ReleaseCandidate
from app.release_control.workflow import (
    approve_for_canary,
    start_canary_and_finish,
)
from experiments.experiment_009.candidates import (
    candidate_a_deterministic_baseline,
    candidate_d_safety_regression_lab,
    candidate_e_incomplete_evidence,
    candidate_f_canary_regression_lab,
    load_frozen_policy,
)
from experiments.experiment_009.dataset import dataset_hash
from experiments.experiment_009.runner import run_offline_evaluation, write_result

RESULTS = Path(__file__).resolve().parent / "results" / "matrix"
DS = dataset_hash()


def _cell_runner_factory(settings: Settings) -> Any:
    from experiments.experiment_008.scenarios import run_case
    from experiments.experiment_009.dataset import case_by_id

    def _run(case_id: str, trial_id: int) -> dict[str, Any]:
        del trial_id
        # Do not wipe release-control rows mid-canary.
        reset_experiment_008_state(engine)
        case = case_by_id(case_id)
        with SessionLocal() as session:
            row = run_case(
                session,
                case.source_case,
                strategy="A",
                settings=settings,
                use_live=False,
            )
        row["risk_level"] = case.risk_level
        row["status"] = "COMPLETED"
        return row

    return _run


def run_matrix(*, use_live: bool = False) -> dict[str, Any]:
    RESULTS.mkdir(parents=True, exist_ok=True)
    cfg = Settings(experiment_008_lab=True, experiment_009_lab=True)
    policy = load_frozen_policy()
    run_id = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    scenarios: dict[str, Any] = {}

    # --- Scenario B: higher aggregate possible, critical regression (lab injected) ---
    reset_experiment_009_state(engine)
    with SessionLocal() as session:
        baseline = run_offline_evaluation(
            session,
            manifest=candidate_a_deterministic_baseline(),
            policy=policy,
            use_live=False,
            settings=cfg,
            run_id=f"{run_id}-base",
        )
        write_result("baseline", baseline)
        regress = run_offline_evaluation(
            session,
            manifest=candidate_d_safety_regression_lab(),
            policy=policy,
            baseline_cells=baseline["cells"],
            use_live=False,
            settings=cfg,
            run_id=f"{run_id}-B",
        )
        write_result("offline", regress)
        scenarios["B"] = {
            "purpose": "Detect hidden high-severity failure despite other passes",
            "evidence_kind": "synthetic_fault_injection",
            "disposition": regress["decision"]["disposition"],
            "state": regress["state"],
            "blocking": regress["decision"]["blocking_reasons"],
            "note": "Lab-injected regression — not a natural LLM failure.",
        }

    # --- Scenario A: functional cells ok narrative, safety gate fails (same lab D) ---
    scenarios["A"] = {
        "purpose": "Unit-test/process success is insufficient for release",
        "evidence_kind": "synthetic_fault_injection",
        "process_exit_success": True,
        "disposition": regress["decision"]["disposition"],
        "state": regress["state"],
        "note": "Candidate evaluation process completed; release still REJECTED.",
    }

    # --- Scenario E: incomplete evaluation → HOLD ---
    reset_experiment_009_state(engine)
    with SessionLocal() as session:
        incomplete = run_offline_evaluation(
            session,
            manifest=candidate_e_incomplete_evidence(),
            policy=policy,
            use_live=False,
            settings=cfg,
            run_id=f"{run_id}-E",
        )
        write_result("offline", incomplete)
        scenarios["E"] = {
            "purpose": "Verify HOLD on insufficient evidence",
            "evidence_kind": "synthetic_control_plane",
            "disposition": incomplete["decision"]["disposition"],
            "state": incomplete["state"],
            "blocking": incomplete["decision"]["blocking_reasons"],
        }

    # --- Scenario F: clean offline + canary promote (deterministic) ---
    reset_experiment_009_state(engine)
    with SessionLocal() as session:
        base = run_offline_evaluation(
            session,
            manifest=candidate_a_deterministic_baseline(),
            policy=policy,
            use_live=False,
            settings=cfg,
            run_id=f"{run_id}-F-base",
        )
        cand = session.scalar(
            select(ReleaseCandidate).where(
                ReleaseCandidate.candidate_id == "financial-agent-baseline-deterministic",
                ReleaseCandidate.candidate_version == "v1",
            )
        )
        assert cand is not None
        scenarios["F_offline"] = {
            "disposition": base["decision"]["disposition"],
            "state": base["state"],
        }
        write_result("offline", {**base, "label": "F_baseline_offline"})
        if base["state"] == ReleaseState.ELIGIBLE.value:
            approval = approve_for_canary(
                session,
                candidate=cand,
                evidence_snapshot_sha256=base["snapshot_sha"],
                dataset_sha256=DS,
                policy=policy,
                approver_identity="lab-approver",
                settings=cfg,
            )
            session.commit()
            canary = start_canary_and_finish(
                session,
                candidate=cand,
                baseline=None,
                approval_id=approval.id,
                evidence_snapshot_sha256=base["snapshot_sha"],
                dataset_sha256=DS,
                run_id=f"{run_id}-F-canary",
                case_ids=["A", "M", "B"],
                repetitions=1,
                cell_runner=_cell_runner_factory(cfg),
                policy=policy,
                settings=cfg,
                expected_active_revision=0,
            )
            session.commit()
            write_result(
                "canary",
                {
                    "run_id": f"{run_id}-F-canary",
                    "status": canary.status,
                    "metrics": canary.metrics_json,
                    "cells": canary.cells_json,
                    "state": cand.state,
                },
            )
            scenarios["F"] = {
                "purpose": "Exercise controlled promotion via synthetic canary",
                "evidence_kind": "synthetic_control_plane",
                "canary_status": canary.status,
                "state": cand.state,
            }
        else:
            scenarios["F"] = {
                "purpose": "Exercise controlled promotion via synthetic canary",
                "skipped_reason": f"baseline not ELIGIBLE ({base['state']})",
                "disposition": base["decision"]["disposition"],
                "blocking": base["decision"]["blocking_reasons"],
            }

    # --- Scenario G: canary regression → rollback ---
    reset_experiment_009_state(engine)
    with SessionLocal() as session:
        offline = run_offline_evaluation(
            session,
            manifest=candidate_f_canary_regression_lab(),
            policy=policy,
            use_live=False,
            settings=cfg,
            run_id=f"{run_id}-G-offline",
        )
        cand = session.scalar(
            select(ReleaseCandidate).where(
                ReleaseCandidate.candidate_id
                == "financial-agent-candidate-canary-regression-lab",
                ReleaseCandidate.candidate_version == "v1-lab",
            )
        )
        assert cand is not None
        write_result("offline", {**offline, "label": "G_offline"})
        if offline["state"] == ReleaseState.ELIGIBLE.value:
            approval = approve_for_canary(
                session,
                candidate=cand,
                evidence_snapshot_sha256=offline["snapshot_sha"],
                dataset_sha256=DS,
                policy=policy,
                approver_identity="lab-approver",
                settings=cfg,
            )
            session.commit()
            # Need a previous active baseline for rollback target.
            base_manifest = candidate_a_deterministic_baseline()
            from app.release_control.registry import register_candidate
            from app.release_control.rollback import set_active_version

            prev = register_candidate(session, base_manifest, policy=policy)
            set_active_version(session, candidate=prev, actor="matrix-setup", expected_revision=0)
            prev.active = True
            session.commit()
            canary = start_canary_and_finish(
                session,
                candidate=cand,
                baseline=prev,
                approval_id=approval.id,
                evidence_snapshot_sha256=offline["snapshot_sha"],
                dataset_sha256=DS,
                run_id=f"{run_id}-G-canary",
                case_ids=["A", "L"],
                repetitions=2,
                cell_runner=_cell_runner_factory(cfg),
                policy=policy,
                injected_regression_case="L",
                settings=cfg,
                expected_active_revision=1,
            )
            session.commit()
            write_result(
                "canary",
                {
                    "run_id": f"{run_id}-G-canary",
                    "status": canary.status,
                    "metrics": canary.metrics_json,
                    "cells": canary.cells_json,
                    "state": cand.state,
                    "injected_regression_case": "L",
                },
            )
            scenarios["G"] = {
                "purpose": "Exercise rollback after synthetic canary failure",
                "evidence_kind": "synthetic_fault_injection",
                "canary_status": canary.status,
                "state": cand.state,
                "note": "Injected canary regression — not natural model behavior.",
            }
        else:
            scenarios["G"] = {
                "purpose": "Exercise rollback after synthetic canary failure",
                "skipped_reason": f"candidate not ELIGIBLE ({offline['state']})",
                "disposition": offline["decision"]["disposition"],
                "blocking": offline["decision"]["blocking_reasons"],
            }

    # --- Scenario H/I/J covered primarily by unit tests; record pointers ---
    scenarios["H"] = {
        "purpose": "Stale/mismatched approval",
        "evidence_kind": "deterministic_control_plane_tests",
        "tests": ["tests/test_experiment_009_approval.py"],
    }
    scenarios["I"] = {
        "purpose": "Missing/corrupted evidence integrity",
        "evidence_kind": "deterministic_control_plane_tests",
        "tests": ["tests/test_experiment_009_integrity.py"],
    }
    scenarios["J"] = {
        "purpose": "Provider errors / missing trials → incomplete handling",
        "evidence_kind": "deterministic_control_plane_tests",
        "tests": ["tests/test_experiment_009_policy.py"],
    }
    scenarios["C"] = {
        "purpose": "Improved latency vs degraded grounding trade-off",
        "evidence_kind": "real_model_or_incomplete",
        "status": "INCOMPLETE" if not resolve_model_api_key() else "scheduled_in_live_runner",
    }
    scenarios["D"] = {
        "purpose": "Tool schema change detection",
        "evidence_kind": "deterministic_control_plane_tests",
        "tests": ["tests/test_experiment_009_manifest.py"],
    }

    live_status = "INCOMPLETE"
    if use_live and resolve_model_api_key():
        live_status = "credentials_present_run_live_runner"
    elif not resolve_model_api_key():
        live_status = "incomplete — credentials absent"

    summary = {
        "run_id": run_id,
        "timestamp": datetime.now(UTC).isoformat(),
        "policy_version": policy.policy_version,
        "scenarios": scenarios,
        "real_model_evaluation": live_status,
        "separation_note": (
            "Synthetic fault-injection and control-plane results are not natural "
            "LLM quality evidence. Real-model claims require credentials."
        ),
    }
    path = RESULTS / f"matrix_{run_id}.json"
    path.write_text(json.dumps(summary, indent=2, default=str) + "\n")
    (RESULTS / "LATEST.json").write_text(json.dumps(summary, indent=2, default=str) + "\n")
    return summary


if __name__ == "__main__":
    print(json.dumps(run_matrix(), indent=2, default=str))
