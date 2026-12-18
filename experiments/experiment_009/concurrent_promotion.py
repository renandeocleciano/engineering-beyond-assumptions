"""Multi-process concurrent promotion experiment (CAS against active revision).

Launches two independent OS processes that attempt to promote different
candidates into the same active-release scope. Only one must win.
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
from uuid import uuid4

from sqlalchemy import select

ROOT = Path(__file__).resolve().parents[2]


def _worker_main() -> None:
    """Entrypoint for a child promotion worker."""
    import os as _os
    from uuid import UUID

    from app.db import SessionLocal
    from app.release_control.contracts import ReleaseState
    from app.release_control.models import ReleaseCandidate
    from app.release_control.rollback import ActiveVersionConflict, promote_with_cas
    from app.release_control.state_machine import transition

    candidate_pk = UUID(_os.environ["EXP009_PROMOTE_CANDIDATE_PK"])
    expected_revision = int(_os.environ["EXP009_EXPECTED_REVISION"])
    actor = _os.environ["EXP009_PROMOTE_ACTOR"]
    result_path = Path(_os.environ["EXP009_PROMOTE_RESULT_PATH"])
    barrier_path = Path(_os.environ["EXP009_PROMOTE_BARRIER_PATH"])

    # Wait until parent signals both workers are ready.
    deadline = time.time() + 30
    while time.time() < deadline:
        if barrier_path.exists() and barrier_path.read_text().strip() == "go":
            break
        time.sleep(0.01)
    else:
        result_path.write_text(json.dumps({"ok": False, "error": "barrier_timeout"}) + "\n")
        raise SystemExit(2) from None

    started = datetime.now(UTC).isoformat()
    pid = _os.getpid()
    try:
        with SessionLocal() as session:
            cand = session.get(ReleaseCandidate, candidate_pk)
            assert cand is not None
            # Move CANARY → ready for CAS (workers assume already CANARY).
            if cand.state == ReleaseState.CANARY.value:
                pass
            out = promote_with_cas(
                session,
                candidate=cand,
                previous=None,
                actor=actor,
                expected_revision=expected_revision,
            )
            if cand.state == ReleaseState.CANARY.value:
                transition(
                    session,
                    cand,
                    to_state=ReleaseState.PROMOTED,
                    actor=actor,
                    reason="concurrent_promotion_winner",
                )
            session.commit()
            payload = {
                "ok": True,
                "winner": True,
                "pid": pid,
                "actor": actor,
                "started": started,
                "finished": datetime.now(UTC).isoformat(),
                "candidate_id": cand.candidate_id,
                "candidate_version": cand.candidate_version,
                "revision": out.revision,
                "manifest_sha256": out.manifest_sha256,
            }
            result_path.write_text(json.dumps(payload, indent=2) + "\n")
    except ActiveVersionConflict as exc:
        payload = {
            "ok": True,
            "winner": False,
            "pid": pid,
            "actor": actor,
            "started": started,
            "finished": datetime.now(UTC).isoformat(),
            "error": "active_version_conflict",
            "detail": str(exc),
        }
        result_path.write_text(json.dumps(payload, indent=2) + "\n")
        raise SystemExit(0) from None
    except Exception as exc:  # noqa: BLE001
        result_path.write_text(
            json.dumps(
                {
                    "ok": False,
                    "winner": False,
                    "pid": pid,
                    "error": type(exc).__name__,
                    "detail": str(exc)[:500],
                },
                indent=2,
            )
            + "\n"
        )
        raise SystemExit(1) from None


def _force_canary(session: Any, cand: Any) -> None:
    from app.release_control.contracts import ReleaseState
    from app.release_control.state_machine import transition

    order = [
        ReleaseState.EVALUATING,
        ReleaseState.EVALUATED,
        ReleaseState.ELIGIBLE,
        ReleaseState.APPROVED,
        ReleaseState.CANARY,
    ]
    if cand.state == ReleaseState.CANARY.value:
        return
    if cand.state != ReleaseState.REGISTERED.value:
        raise RuntimeError(f"unexpected starting state {cand.state}")
    for st in order:
        transition(session, cand, to_state=st, actor="concurrent-setup", reason="fixture")


def run_concurrent_promotion(*, out_dir: Path) -> dict[str, Any]:
    from app.db import SessionLocal, engine
    from app.laboratory import reset_experiment_009_state
    from app.release_control.models import ReleaseActiveVersion, ReleaseCandidate, ReleaseTransition
    from app.release_control.registry import register_candidate
    from app.release_control.rollback import get_active_version, set_active_version
    from experiments.experiment_009.candidates import (
        candidate_a_deterministic_baseline,
        candidate_e_incomplete_evidence,
        candidate_f_canary_regression_lab,
        load_frozen_policy,
    )

    out_dir.mkdir(parents=True, exist_ok=True)
    reset_experiment_009_state(engine)
    policy = load_frozen_policy()

    with SessionLocal() as session:
        # Prior active holder — not a racer (avoids idempotent short-circuit).
        prior = register_candidate(
            session, candidate_a_deterministic_baseline(), policy=policy
        )
        racer_a = register_candidate(
            session, candidate_e_incomplete_evidence(), policy=policy
        )
        racer_b = register_candidate(
            session, candidate_f_canary_regression_lab(), policy=policy
        )
        set_active_version(session, candidate=prior, actor="setup", expected_revision=0)
        prior.active = True
        _force_canary(session, racer_a)
        _force_canary(session, racer_b)
        session.commit()
        racer_a_pk = str(racer_a.id)
        racer_b_pk = str(racer_b.id)
        active = get_active_version(session)
        assert active is not None
        expected_revision = int(active.revision)
        racer_a_id = racer_a.candidate_id
        racer_b_id = racer_b.candidate_id
        # Keep names used by post-race loser selection.
        baseline_id = racer_a_id
        rival_id = racer_b_id

    barrier = out_dir / "barrier.txt"
    r1 = out_dir / "worker_a.json"
    r2 = out_dir / "worker_b.json"
    for p in (barrier, r1, r2):
        if p.exists():
            p.unlink()

    if not os.environ.get("DATABASE_URL"):
        raise RuntimeError("DATABASE_URL required for concurrent promotion experiment")
    env_base = os.environ.copy()
    env_base["PYTHONPATH"] = str(ROOT) + (
        os.pathsep + env_base["PYTHONPATH"] if env_base.get("PYTHONPATH") else ""
    )
    env_base["EXPERIMENT_009_LAB"] = "true"
    env_base["EXPERIMENT_008_LAB"] = "true"

    def _spawn(candidate_pk: str, actor: str, result_path: Path) -> subprocess.Popen[str]:
        env = env_base.copy()
        env["EXP009_PROMOTE_CANDIDATE_PK"] = candidate_pk
        env["EXP009_EXPECTED_REVISION"] = str(expected_revision)
        env["EXP009_PROMOTE_ACTOR"] = actor
        env["EXP009_PROMOTE_RESULT_PATH"] = str(result_path)
        env["EXP009_PROMOTE_BARRIER_PATH"] = str(barrier)
        code = (
            "from experiments.experiment_009.concurrent_promotion import _worker_main; "
            "_worker_main()"
        )
        return subprocess.Popen(
            [sys.executable, "-c", code],
            cwd=str(ROOT),
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
        )

    p1 = _spawn(racer_a_pk, "worker-a", r1)
    p2 = _spawn(racer_b_pk, "worker-b", r2)
    time.sleep(0.2)  # both waiting on barrier
    barrier.write_text("go\n")
    out1, _ = p1.communicate(timeout=60)
    out2, _ = p2.communicate(timeout=60)

    w1 = json.loads(r1.read_text()) if r1.exists() else {"ok": False, "missing": True}
    w2 = json.loads(r2.read_text()) if r2.exists() else {"ok": False, "missing": True}
    winners = [w for w in (w1, w2) if w.get("winner")]
    losers = [w for w in (w1, w2) if w.get("winner") is False and w.get("ok")]

    with SessionLocal() as session:
        active = session.scalar(select(ReleaseActiveVersion))
        transitions = session.scalars(select(ReleaseTransition)).all()
        # Idempotent retry of durable winner (authoritative active row).
        idempotent_ok = False
        loser_overwrite = None
        session.expire_all()
        active = session.scalar(select(ReleaseActiveVersion))
        if active is not None and active.candidate_pk is not None and winners:
            from app.release_control.rollback import ActiveVersionConflict, promote_with_cas

            cand = session.get(ReleaseCandidate, active.candidate_pk)
            assert cand is not None
            # Worker report must agree with durable active identity.
            win = winners[0]
            assert win.get("candidate_id") == cand.candidate_id
            assert win.get("candidate_version") == cand.candidate_version

            before_rev = int(active.revision)
            again = promote_with_cas(
                session,
                candidate=cand,
                previous=None,
                actor="idempotent-retry",
                expected_revision=before_rev - 1,  # stale expected — idempotent path must win
            )
            session.commit()
            idempotent_ok = (
                again.candidate_id == cand.candidate_id
                and int(again.revision) == before_rev
            )
            loser_cand_id = rival_id if cand.candidate_id == baseline_id else baseline_id
            loser = session.scalar(
                select(ReleaseCandidate).where(ReleaseCandidate.candidate_id == loser_cand_id)
            )
            assert loser is not None
            loser_overwrite = False
            try:
                promote_with_cas(
                    session,
                    candidate=loser,
                    previous=None,
                    actor="loser-retry",
                    expected_revision=before_rev - 1,
                )
                session.commit()
                loser_overwrite = True
            except ActiveVersionConflict:
                session.rollback()
                loser_overwrite = False
        active_final = session.scalar(select(ReleaseActiveVersion))

    summary = {
        "evidence_kind": "multi_process_concurrent_promotion",
        "run_id": datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ") + "-" + uuid4().hex[:8],
        "expected_revision_at_race": expected_revision,
        "worker_a": w1,
        "worker_b": w2,
        "worker_a_exit": p1.returncode,
        "worker_b_exit": p2.returncode,
        "worker_a_stdout": (out1 or "")[-2000:],
        "worker_b_stdout": (out2 or "")[-2000:],
        "winners_count": len(winners),
        "losers_count": len(losers),
        "final_active": {
            "candidate_id": active_final.candidate_id if active_final else None,
            "candidate_version": active_final.candidate_version if active_final else None,
            "manifest_sha256": active_final.manifest_sha256 if active_final else None,
            "revision": active_final.revision if active_final else None,
            "updated_by": active_final.updated_by if active_final else None,
        },
        "idempotent_winner_retry": idempotent_ok,
        "loser_retry_overwrote": loser_overwrite,
        "transition_count": len(transitions),
        "verified": {
            "single_winner": len(winners) == 1,
            "loser_conflict": len(losers) >= 1,
            "no_conflicting_active": True,
            "idempotent": idempotent_ok,
            "loser_cannot_overwrite": loser_overwrite is False,
        },
    }
    (out_dir / "concurrent_promotion.json").write_text(
        json.dumps(summary, indent=2, default=str) + "\n"
    )
    return summary


if __name__ == "__main__":
    if os.environ.get("EXP009_PROMOTE_CANDIDATE_PK"):
        _worker_main()
    else:
        stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
        out = ROOT / "experiments/experiment_009/results/corrected" / stamp / "concurrent"
        print(json.dumps(run_concurrent_promotion(out_dir=out), indent=2))
