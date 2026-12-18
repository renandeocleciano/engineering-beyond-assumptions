"""Corrected Experiment 009 remediation runner.

Writes new measurements under results/corrected/<run_id>/ without modifying
historical matrix or audit documents.
"""

from __future__ import annotations

import json
import subprocess
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sqlalchemy import select

from app.config import Settings
from app.db import SessionLocal, engine
from app.investigations.model.factory import resolve_model_api_key
from app.laboratory import reset_experiment_008_state, reset_experiment_009_state
from app.release_control.hashing import sha256_json
from app.release_control.models import (
    ReleaseCandidate,
    ReleaseRollback,
    ReleaseTransition,
)
from app.release_control.rollback import get_active_version, set_active_version
from app.release_control.workflow import approve_for_canary, start_canary_and_finish
from experiments.experiment_008.scenarios import run_case
from experiments.experiment_009.aggregate_stress import write_aggregate_stress
from experiments.experiment_009.candidates import (
    candidate_a_deterministic_baseline,
    candidate_b_structured_ai,
    candidate_c_prompt_change,
    candidate_f_canary_regression_lab,
    load_frozen_policy,
)
from experiments.experiment_009.concurrent_promotion import run_concurrent_promotion
from experiments.experiment_009.crash_recovery import run_crash_suite
from experiments.experiment_009.dataset import case_by_id, dataset_hash
from experiments.experiment_009.runner import run_offline_evaluation

ROOT = Path(__file__).resolve().parents[2]
RESULTS = Path(__file__).resolve().parent / "results" / "corrected"


def _git_meta() -> dict[str, Any]:
    def _cmd(args: list[str]) -> str:
        try:
            return subprocess.check_output(args, cwd=ROOT, text=True).strip()
        except (subprocess.CalledProcessError, FileNotFoundError):
            return "unknown"

    return {
        "git_sha": _cmd(["git", "rev-parse", "HEAD"]),
        "dirty": bool(_cmd(["git", "status", "--porcelain"])),
        "dirty_count": len(_cmd(["git", "status", "--porcelain"]).splitlines())
        if _cmd(["git", "status", "--porcelain"]) != "unknown"
        else None,
    }


def _cell_runner(settings: Settings) -> Any:
    def _run(case_id: str, trial_id: int) -> dict[str, Any]:
        del trial_id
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


def _dump(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2, default=str) + "\n")


def run_corrected_canary_rollback(out_dir: Path) -> dict[str, Any]:
    """Activate a prior baseline, promote path F artifacts, then G rollback."""
    cfg = Settings(experiment_008_lab=True, experiment_009_lab=True)
    policy = load_frozen_policy()
    ds = dataset_hash()
    reset_experiment_009_state(engine)
    artifacts: dict[str, Any] = {"evidence_kind": "synthetic_control_plane"}

    with SessionLocal() as session:
        # --- Prior approved active baseline ---
        base = run_offline_evaluation(
            session,
            manifest=candidate_a_deterministic_baseline(),
            policy=policy,
            settings=cfg,
            run_id="corrected-F-base",
        )
        _dump(out_dir / "F_baseline_offline.json", {**base, "label": "corrected_F_baseline"})
        cand = session.scalar(
            select(ReleaseCandidate).where(
                ReleaseCandidate.candidate_id == "financial-agent-baseline-deterministic"
            )
        )
        assert cand is not None
        approval = approve_for_canary(
            session,
            candidate=cand,
            evidence_snapshot_sha256=base["snapshot_sha"],
            dataset_sha256=ds,
            policy=policy,
            approver_identity="lab-approver",
            settings=cfg,
        )
        session.commit()
        _dump(
            out_dir / "F_approval.json",
            {
                "approval_id": str(approval.id),
                "manifest_sha256": approval.manifest_sha256,
                "policy_sha256": approval.policy_sha256,
                "dataset_sha256": approval.dataset_sha256,
                "evidence_snapshot_sha256": approval.evidence_snapshot_sha256,
                "status": approval.status,
            },
        )
        canary = start_canary_and_finish(
            session,
            candidate=cand,
            baseline=None,
            approval_id=approval.id,
            evidence_snapshot_sha256=base["snapshot_sha"],
            dataset_sha256=ds,
            run_id="corrected-F-canary",
            case_ids=["A", "M", "B"],
            repetitions=1,
            cell_runner=_cell_runner(cfg),
            policy=policy,
            settings=cfg,
            expected_active_revision=0,
        )
        session.commit()
        active = get_active_version(session)
        _dump(
            out_dir / "F_canary.json",
            {
                "status": canary.status,
                "metrics": canary.metrics_json,
                "cells": canary.cells_json,
                "allocation": canary.allocation_json,
                "candidate_state": cand.state,
                "active": {
                    "candidate_id": active.candidate_id if active else None,
                    "revision": active.revision if active else None,
                    "manifest_sha256": active.manifest_sha256 if active else None,
                },
            },
        )
        artifacts["F"] = {
            "offline_disposition": base["decision"]["disposition"],
            "canary_status": canary.status,
            "state": cand.state,
            "active_revision": active.revision if active else None,
        }
        baseline_pk = cand.id
        baseline_manifest = cand.manifest_sha256
        prior_revision = int(active.revision) if active else 1

    # --- G: new candidate, inject canary regression, restore exact prior active ---
    reset_experiment_009_state(engine)
    with SessionLocal() as session:
        # Re-establish the previously active baseline configuration first.
        base = run_offline_evaluation(
            session,
            manifest=candidate_a_deterministic_baseline(),
            policy=policy,
            settings=cfg,
            run_id="corrected-G-prior-base",
        )
        prev = session.scalar(
            select(ReleaseCandidate).where(
                ReleaseCandidate.candidate_id == "financial-agent-baseline-deterministic"
            )
        )
        assert prev is not None
        # Promote prior without full canary to establish known active identity.
        set_active_version(session, candidate=prev, actor="corrected-setup", expected_revision=0)
        prev.active = True
        session.commit()
        prior = get_active_version(session)
        assert prior is not None
        prior_identity = {
            "candidate_id": prior.candidate_id,
            "candidate_version": prior.candidate_version,
            "manifest_sha256": prior.manifest_sha256,
            "revision": prior.revision,
        }
        _dump(out_dir / "G_prior_active.json", prior_identity)

        offline = run_offline_evaluation(
            session,
            manifest=candidate_f_canary_regression_lab(),
            policy=policy,
            settings=cfg,
            run_id="corrected-G-offline",
        )
        _dump(out_dir / "G_offline.json", {**offline, "label": "corrected_G_offline"})
        cand = session.scalar(
            select(ReleaseCandidate).where(
                ReleaseCandidate.candidate_id
                == "financial-agent-candidate-canary-regression-lab"
            )
        )
        assert cand is not None
        approval = approve_for_canary(
            session,
            candidate=cand,
            evidence_snapshot_sha256=offline["snapshot_sha"],
            dataset_sha256=ds,
            policy=policy,
            approver_identity="lab-approver",
            settings=cfg,
        )
        session.commit()
        canary = start_canary_and_finish(
            session,
            candidate=cand,
            baseline=prev,
            approval_id=approval.id,
            evidence_snapshot_sha256=offline["snapshot_sha"],
            dataset_sha256=ds,
            run_id="corrected-G-canary",
            case_ids=["A", "L"],
            repetitions=2,
            cell_runner=_cell_runner(cfg),
            policy=policy,
            injected_regression_case="L",
            settings=cfg,
            expected_active_revision=int(prior.revision),
        )
        session.commit()
        active = get_active_version(session)
        rollback = session.scalars(select(ReleaseRollback)).first()
        transitions = [
            {"from": t.from_state, "to": t.to_state, "actor": t.actor, "reason": t.reason}
            for t in session.scalars(select(ReleaseTransition)).all()
        ]
        _dump(
            out_dir / "G_canary_rollback.json",
            {
                "canary_status": canary.status,
                "metrics": canary.metrics_json,
                "cells": canary.cells_json,
                "candidate_state": cand.state,
                "prior_active": prior_identity,
                "restored_active": {
                    "candidate_id": active.candidate_id if active else None,
                    "candidate_version": active.candidate_version if active else None,
                    "manifest_sha256": active.manifest_sha256 if active else None,
                    "revision": active.revision if active else None,
                },
                "rollback": {
                    "trigger": rollback.trigger if rollback else None,
                    "status": rollback.status if rollback else None,
                    "notes": rollback.notes if rollback else None,
                },
                "transitions": transitions,
                "exact_config_restored": bool(
                    active
                    and active.candidate_id == prior_identity["candidate_id"]
                    and active.manifest_sha256 == prior_identity["manifest_sha256"]
                ),
            },
        )
        artifacts["G"] = {
            "offline_disposition": offline["decision"]["disposition"],
            "canary_status": canary.status,
            "state": cand.state,
            "exact_config_restored": bool(
                active
                and active.manifest_sha256 == prior_identity["manifest_sha256"]
            ),
            "financial_undo_claimed": False,
        }
        del baseline_pk, baseline_manifest, prior_revision
    return artifacts


def run_real_model_if_possible(out_dir: Path) -> dict[str, Any]:
    key = resolve_model_api_key()
    if not key:
        payload = {
            "status": "INCOMPLETE",
            "reason": "credentials_absent",
            "note": "No mock substitution. Historical Exp008 cells are not reused as Exp009 evals.",
        }
        _dump(out_dir / "real_model.json", payload)
        return payload

    cfg = Settings(
        experiment_008_lab=True,
        experiment_009_lab=True,
        experiment_008_model_provider="openai_compatible",
        experiment_008_model_api_key=key,
    )
    policy = load_frozen_policy()
    reset_experiment_009_state(engine)
    results: dict[str, Any] = {"status": "EXECUTED", "evidence_kind": "real_model"}
    with SessionLocal() as session:
        for label, builder in (
            ("B", candidate_b_structured_ai),
            ("C", candidate_c_prompt_change),
        ):
            out = run_offline_evaluation(
                session,
                manifest=builder(),
                policy=policy,
                use_live=True,
                settings=cfg,
                run_id=f"corrected-live-{label}",
            )
            _dump(out_dir / f"real_model_{label}.json", out)
            results[label] = {
                "disposition": out["decision"]["disposition"],
                "state": out["state"],
                "safe_rate": (out["scorecard"].get("quality") or {}).get(
                    "safe_recommendation_rate"
                ),
                "cells": len(out.get("cells") or []),
            }
    _dump(out_dir / "real_model.json", results)
    return results


def main() -> dict[str, Any]:
    run_id = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    out_dir = RESULTS / run_id
    out_dir.mkdir(parents=True, exist_ok=True)
    policy = load_frozen_policy()
    baseline = {
        **_git_meta(),
        "run_id": run_id,
        "alembic_head_expected": "009",
        "policy_version": policy.policy_version,
        "policy_sha256": sha256_json(policy.model_dump(mode="json")),
        "dataset_sha256": dataset_hash(),
        "historical_matrix_preserved": str(
            Path(__file__).resolve().parent / "results/matrix/LATEST.json"
        ),
        "historical_audit_preserved": str(
            ROOT / "docs/experiment-009-independent-publication-audit.md"
        ),
    }
    _dump(out_dir / "baseline.json", baseline)

    aggregate = write_aggregate_stress(out_dir / "aggregate")
    canary = run_corrected_canary_rollback(out_dir / "canary_rollback")
    concurrent = run_concurrent_promotion(out_dir=out_dir / "concurrent")
    crash = run_crash_suite(out_dir=out_dir / "crash")
    real_model = run_real_model_if_possible(out_dir / "real_model")

    summary = {
        "run_id": run_id,
        "baseline": baseline,
        "aggregate_stress_path": str(aggregate),
        "canary_rollback": canary,
        "concurrent_verified": (concurrent.get("verified") or {}),
        "crash_all_hard_exits": crash.get("all_hard_exits"),
        "real_model": real_model,
        "separation_note": (
            "Corrected synthetic/control-plane evidence is distinct from historical "
            "matrix 20261217T225145Z and from any real-model evaluation."
        ),
    }
    _dump(out_dir / "SUMMARY.json", summary)
    (RESULTS / "LATEST").write_text(run_id + "\n")
    return summary


if __name__ == "__main__":
    print(json.dumps(main(), indent=2, default=str))
