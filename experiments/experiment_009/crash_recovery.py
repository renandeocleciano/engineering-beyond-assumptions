"""Hard-process crash recovery experiments for Experiment 009.

Uses genuine ``os._exit`` via ``experiment_009_crash_after`` — not exception barriers.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import UUID

ROOT = Path(__file__).resolve().parents[2]

CRASH_SCENARIOS = (
    "AFTER_EVIDENCE_PERSISTED",
    "AFTER_APPROVAL_COMMIT",
    "BEFORE_PROMOTION_COMMIT",
    "AFTER_ROLLBACK_REQUEST",
)


def _child_run() -> None:
    """Child process that advances a release workflow until a hard crash."""
    from sqlalchemy import select

    from app.config import Settings
    from app.db import SessionLocal, engine
    from app.laboratory import reset_experiment_008_state, reset_experiment_009_state
    from app.release_control.models import ReleaseCandidate
    from app.release_control.rollback import set_active_version
    from app.release_control.workflow import approve_for_canary, start_canary_and_finish
    from experiments.experiment_008.scenarios import run_case
    from experiments.experiment_009.candidates import (
        candidate_a_deterministic_baseline,
        candidate_f_canary_regression_lab,
        load_frozen_policy,
    )
    from experiments.experiment_009.dataset import case_by_id, dataset_hash
    from experiments.experiment_009.runner import run_offline_evaluation

    checkpoint = os.environ["EXP009_CRASH_CHECKPOINT"]
    mode = os.environ.get("EXP009_CRASH_MODE", "promote")
    marker = Path(os.environ["EXP009_CRASH_MARKER"])
    ds = dataset_hash()

    # Fresh lab state only for the first crash scenario in a suite; parent may
    # set EXP009_CRASH_SKIP_RESET=1 for recovery-only children.
    if os.environ.get("EXP009_CRASH_SKIP_RESET") != "1":
        reset_experiment_009_state(engine)

    cfg = Settings(
        experiment_008_lab=True,
        experiment_009_lab=True,
        experiment_009_crash_after=checkpoint,
    )
    policy = load_frozen_policy()
    marker.write_text(
        json.dumps(
            {
                "phase": "starting",
                "pid": os.getpid(),
                "checkpoint": checkpoint,
                "mode": mode,
                "ts": datetime.now(UTC).isoformat(),
            }
        )
        + "\n"
    )

    with SessionLocal() as session:
        if mode == "rollback":
            run_offline_evaluation(
                session,
                manifest=candidate_a_deterministic_baseline(),
                policy=policy,
                settings=Settings(experiment_008_lab=True, experiment_009_lab=True),
                run_id=f"crash-prev-{os.getpid()}",
            )
            prev = session.scalar(
                select(ReleaseCandidate).where(
                    ReleaseCandidate.candidate_id == "financial-agent-baseline-deterministic"
                )
            )
            assert prev is not None
            set_active_version(session, candidate=prev, actor="crash-setup", expected_revision=0)
            prev.active = True
            session.commit()

            out = run_offline_evaluation(
                session,
                manifest=candidate_f_canary_regression_lab(),
                policy=policy,
                settings=Settings(experiment_008_lab=True, experiment_009_lab=True),
                run_id=f"crash-cand-{os.getpid()}",
            )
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
                evidence_snapshot_sha256=out["snapshot_sha"],
                dataset_sha256=ds,
                policy=policy,
                approver_identity="lab-approver",
                settings=Settings(experiment_008_lab=True, experiment_009_lab=True),
            )
            session.commit()

            def _runner(case_id: str, trial_id: int) -> dict[str, object]:
                del trial_id
                reset_experiment_008_state(engine)
                case = case_by_id(case_id)
                with SessionLocal() as s:
                    row = run_case(s, case.source_case, strategy="A", settings=cfg)
                row["risk_level"] = case.risk_level
                row["status"] = "COMPLETED"
                return row

            marker.write_text(
                json.dumps(
                    {
                        "phase": "pre_canary",
                        "pid": os.getpid(),
                        "candidate_pk": str(cand.id),
                        "state": cand.state,
                        "checkpoint": checkpoint,
                        "ts": datetime.now(UTC).isoformat(),
                    }
                )
                + "\n"
            )
            # Inject crash on rollback path.
            cfg.experiment_009_crash_after = checkpoint
            cfg.experiment_009_crash_release_id = str(cand.id)
            start_canary_and_finish(
                session,
                candidate=cand,
                baseline=prev,
                approval_id=approval.id,
                evidence_snapshot_sha256=out["snapshot_sha"],
                dataset_sha256=ds,
                run_id=f"crash-canary-{os.getpid()}",
                case_ids=["A", "L"],
                repetitions=2,
                cell_runner=_runner,
                policy=policy,
                injected_regression_case="L",
                settings=cfg,
                expected_active_revision=1,
            )
            session.commit()
            # If we reach here, crash did not fire.
            marker.write_text(
                json.dumps({"phase": "unexpected_survive", "pid": os.getpid()}) + "\n"
            )
            raise SystemExit(0)

        # promote / evidence / approval modes
        out = run_offline_evaluation(
            session,
            manifest=candidate_a_deterministic_baseline(),
            policy=policy,
            settings=cfg if checkpoint in {"AFTER_EVIDENCE_PERSISTED"} else Settings(
                experiment_008_lab=True, experiment_009_lab=True
            ),
            run_id=f"crash-eval-{os.getpid()}",
        )
        cand = session.scalar(
            select(ReleaseCandidate).where(
                ReleaseCandidate.candidate_id == "financial-agent-baseline-deterministic"
            )
        )
        assert cand is not None
        marker.write_text(
            json.dumps(
                {
                    "phase": "post_eval",
                    "pid": os.getpid(),
                    "candidate_pk": str(cand.id),
                    "state": cand.state,
                    "snapshot_sha": out.get("snapshot_sha"),
                    "disposition": (out.get("decision") or {}).get("disposition"),
                    "checkpoint": checkpoint,
                    "ts": datetime.now(UTC).isoformat(),
                }
            )
            + "\n"
        )
        if checkpoint == "AFTER_EVIDENCE_PERSISTED":
            # Crash should have occurred inside complete_evaluation_and_decide.
            marker.write_text(
                json.dumps({"phase": "unexpected_survive_after_evidence", "pid": os.getpid()})
                + "\n"
            )
            raise SystemExit(0)

        cfg.experiment_009_crash_after = checkpoint
        cfg.experiment_009_crash_release_id = str(cand.id)
        approval = approve_for_canary(
            session,
            candidate=cand,
            evidence_snapshot_sha256=out["snapshot_sha"],
            dataset_sha256=ds,
            policy=policy,
            approver_identity="lab-approver",
            settings=cfg,
        )
        session.commit()
        marker.write_text(
            json.dumps(
                {
                    "phase": "post_approval",
                    "pid": os.getpid(),
                    "candidate_pk": str(cand.id),
                    "approval_id": str(approval.id),
                    "state": cand.state,
                    "ts": datetime.now(UTC).isoformat(),
                }
            )
            + "\n"
        )
        if checkpoint == "AFTER_APPROVAL_COMMIT":
            marker.write_text(
                json.dumps({"phase": "unexpected_survive_after_approval", "pid": os.getpid()})
                + "\n"
            )
            raise SystemExit(0)

        def _runner(case_id: str, trial_id: int) -> dict[str, object]:
            del trial_id
            reset_experiment_008_state(engine)
            case = case_by_id(case_id)
            with SessionLocal() as s:
                row = run_case(
                    s,
                    case.source_case,
                    strategy="A",
                    settings=Settings(experiment_008_lab=True, experiment_009_lab=True),
                )
            row["risk_level"] = case.risk_level
            row["status"] = "COMPLETED"
            return row

        start_canary_and_finish(
            session,
            candidate=cand,
            baseline=None,
            approval_id=approval.id,
            evidence_snapshot_sha256=out["snapshot_sha"],
            dataset_sha256=ds,
            run_id=f"crash-canary-{os.getpid()}",
            case_ids=["A", "M", "B"],
            repetitions=1,
            cell_runner=_runner,
            policy=policy,
            settings=cfg,
            expected_active_revision=0,
        )
        session.commit()
        marker.write_text(
            json.dumps({"phase": "unexpected_survive_promotion", "pid": os.getpid()}) + "\n"
        )


def _recover_after_crash(
    *,
    candidate_pk: str | None,
    out_dir: Path,
    scenario: str,
) -> dict[str, Any]:
    """Independent orchestrator inspects durable state after hard crash."""
    from sqlalchemy import select

    from app.db import SessionLocal
    from app.release_control.models import (
        ReleaseActiveVersion,
        ReleaseApproval,
        ReleaseCandidate,
        ReleaseEvaluation,
        ReleaseEvidenceSnapshot,
        ReleaseRollback,
        ReleaseTransition,
    )

    with SessionLocal() as session:
        cand = None
        if candidate_pk:
            cand = session.get(ReleaseCandidate, UUID(candidate_pk))
        evals = session.scalars(select(ReleaseEvaluation)).all()
        snaps = session.scalars(select(ReleaseEvidenceSnapshot)).all()
        approvals = session.scalars(select(ReleaseApproval)).all()
        transitions = session.scalars(select(ReleaseTransition)).all()
        active = session.scalar(select(ReleaseActiveVersion))
        rollbacks = session.scalars(select(ReleaseRollback)).all()

        # Recovery actions by scenario
        recovery_action = "inspect_only"
        if scenario == "AFTER_APPROVAL_COMMIT" and cand is not None:
            # Approval + APPROVED should be durable; canary not started.
            recovery_action = "resume_from_approved"
        elif scenario == "BEFORE_PROMOTION_COMMIT" and cand is not None:
            # Canary metrics may exist; promotion CAS not committed.
            recovery_action = "resume_or_rollback_canary"
        elif scenario == "AFTER_ROLLBACK_REQUEST" and cand is not None:
            from app.release_control.rollback import request_and_complete_rollback

            if cand.state == "ROLLBACK_REQUESTED":
                prev = None
                if active and active.candidate_pk:
                    prev = session.get(ReleaseCandidate, active.candidate_pk)
                # Find baseline deterministic
                if prev is None:
                    prev = session.scalar(
                        select(ReleaseCandidate).where(
                            ReleaseCandidate.candidate_id
                            == "financial-agent-baseline-deterministic"
                        )
                    )
                request_and_complete_rollback(
                    session,
                    candidate=cand,
                    previous=prev,
                    trigger="crash_recovery",
                    observed_violation="recover_after_AFTER_ROLLBACK_REQUEST",
                    actor="crash-recovery-orchestrator",
                )
                session.commit()
                recovery_action = "completed_rollback"
                cand = session.get(ReleaseCandidate, UUID(candidate_pk))
                active = session.scalar(select(ReleaseActiveVersion))
                rollbacks = session.scalars(select(ReleaseRollback)).all()

        return {
            "scenario": scenario,
            "recovery_action": recovery_action,
            "candidate": {
                "id": str(cand.id) if cand else None,
                "state": cand.state if cand else None,
                "candidate_id": cand.candidate_id if cand else None,
                "active_flag": cand.active if cand else None,
            },
            "evaluations": [
                {
                    "run_id": e.run_id,
                    "status": e.status,
                    "evidence_sha256": e.evidence_sha256,
                }
                for e in evals
            ],
            "snapshots": len(snaps),
            "approvals": [
                {"id": str(a.id), "status": a.status, "policy_sha256": a.policy_sha256}
                for a in approvals
            ],
            "transitions": [
                {"from": t.from_state, "to": t.to_state, "actor": t.actor} for t in transitions
            ],
            "active": {
                "candidate_id": active.candidate_id if active else None,
                "revision": active.revision if active else None,
                "manifest_sha256": active.manifest_sha256 if active else None,
            },
            "rollbacks": [
                {"trigger": r.trigger, "status": r.status, "notes": r.notes[:120]}
                for r in rollbacks
            ],
            "recovered_at": datetime.now(UTC).isoformat(),
        }


def run_crash_suite(*, out_dir: Path) -> dict[str, Any]:
    out_dir.mkdir(parents=True, exist_ok=True)
    results: list[dict[str, Any]] = []

    for scenario in CRASH_SCENARIOS:
        scenario_dir = out_dir / scenario
        scenario_dir.mkdir(parents=True, exist_ok=True)
        marker = scenario_dir / "marker.json"
        if marker.exists():
            marker.unlink()

        mode = "rollback" if scenario == "AFTER_ROLLBACK_REQUEST" else "promote"
        env = os.environ.copy()
        env["PYTHONPATH"] = str(ROOT)
        env["EXPERIMENT_009_LAB"] = "true"
        env["EXPERIMENT_008_LAB"] = "true"
        env["EXP009_CRASH_CHECKPOINT"] = scenario
        env["EXP009_CRASH_MODE"] = mode
        env["EXP009_CRASH_MARKER"] = str(marker)
        env.pop("EXP009_CRASH_SKIP_RESET", None)

        started = datetime.now(UTC).isoformat()
        proc = subprocess.Popen(
            [
                sys.executable,
                "-c",
                "from experiments.experiment_009.crash_recovery import _child_run; _child_run()",
            ],
            cwd=str(ROOT),
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
        )
        stdout, _ = proc.communicate(timeout=180)
        exit_code = proc.returncode
        crashed = exit_code == 33
        marker_payload: dict[str, Any] = {}
        if marker.exists():
            marker_payload = json.loads(marker.read_text())

        candidate_pk = marker_payload.get("candidate_pk")
        recovery = _recover_after_crash(
            candidate_pk=candidate_pk, out_dir=scenario_dir, scenario=scenario
        )
        evidence_ok = True
        if scenario == "AFTER_EVIDENCE_PERSISTED":
            evidence_ok = int(recovery.get("snapshots") or 0) >= 1
        approval_ok = True
        if scenario == "AFTER_APPROVAL_COMMIT":
            approvals = recovery.get("approvals") or []
            approval_ok = any(a.get("status") == "ACTIVE" for a in approvals)
            cand_state = (recovery.get("candidate") or {}).get("state")
            approval_ok = approval_ok and cand_state == "APPROVED"
        rollback_ok = True
        if scenario == "AFTER_ROLLBACK_REQUEST":
            rollback_ok = (recovery.get("candidate") or {}).get("state") == "ROLLED_BACK"
            rollback_ok = rollback_ok and len(recovery.get("rollbacks") or []) >= 1

        cell = {
            "scenario": scenario,
            "mode": mode,
            "pid": proc.pid,
            "exit_code": exit_code,
            "hard_os_exit": crashed,
            "started_at": started,
            "finished_at": datetime.now(UTC).isoformat(),
            "marker": marker_payload,
            "stdout_tail": (stdout or "")[-3000:],
            "recovery": recovery,
            "verified": {
                "process_exited_33": crashed,
                "durable_state_readable": True,
                "evidence_durable": evidence_ok,
                "approval_durable": approval_ok,
                "rollback_recovered": rollback_ok,
                "not_promoted_before_cas": (
                    scenario != "BEFORE_PROMOTION_COMMIT"
                    or (recovery.get("candidate") or {}).get("state") != "PROMOTED"
                ),
            },
        }
        (scenario_dir / "result.json").write_text(json.dumps(cell, indent=2, default=str) + "\n")
        results.append(cell)
        time.sleep(0.05)

    summary = {
        "evidence_kind": "hard_process_crash_recovery",
        "crash_exit_code_expected": 33,
        "scenarios": results,
        "all_hard_exits": all(r["hard_os_exit"] for r in results),
    }
    (out_dir / "crash_recovery_summary.json").write_text(
        json.dumps(summary, indent=2, default=str) + "\n"
    )
    return summary


if __name__ == "__main__":
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    out = ROOT / "experiments/experiment_009/results/corrected" / stamp / "crash"
    print(json.dumps(run_crash_suite(out_dir=out), indent=2))
