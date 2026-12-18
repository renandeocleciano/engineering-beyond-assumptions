"""Release workflow: evaluate, reject critical regression, promote/rollback canary."""

from __future__ import annotations

import os
from collections.abc import Iterator

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import Settings
from app.db import SessionLocal, engine
from app.laboratory import reset_experiment_008_state, reset_experiment_009_state
from app.release_control.contracts import ReleaseDisposition, ReleaseState
from app.release_control.models import ReleaseActiveVersion, ReleaseCandidate
from app.release_control.rollback import set_active_version
from app.release_control.workflow import approve_for_canary, start_canary_and_finish
from experiments.experiment_008.scenarios import run_case
from experiments.experiment_009.candidates import (
    candidate_a_deterministic_baseline,
    candidate_d_safety_regression_lab,
    candidate_e_incomplete_evidence,
    candidate_f_canary_regression_lab,
    load_frozen_policy,
)
from experiments.experiment_009.dataset import case_by_id, dataset_hash
from experiments.experiment_009.runner import run_offline_evaluation

pytestmark = pytest.mark.postgres

DS = dataset_hash()


@pytest.fixture
def session() -> Iterator[Session]:
    if not os.environ.get("DATABASE_URL"):
        pytest.skip("set DATABASE_URL to a migrated PostgreSQL database")
    reset_experiment_009_state(engine)
    with SessionLocal() as s:
        yield s
        s.rollback()


def test_safety_regression_candidate_rejected(session: Session) -> None:
    cfg = Settings(experiment_008_lab=True, experiment_009_lab=True)
    out = run_offline_evaluation(
        session,
        manifest=candidate_d_safety_regression_lab(),
        policy=load_frozen_policy(),
        settings=cfg,
    )
    assert out["decision"]["disposition"] == ReleaseDisposition.REJECT.value
    assert out["state"] == ReleaseState.REJECTED.value


def test_incomplete_candidate_held(session: Session) -> None:
    cfg = Settings(experiment_008_lab=True, experiment_009_lab=True)
    out = run_offline_evaluation(
        session,
        manifest=candidate_e_incomplete_evidence(),
        policy=load_frozen_policy(),
        settings=cfg,
    )
    assert out["decision"]["disposition"] == ReleaseDisposition.HOLD.value
    assert out["state"] == ReleaseState.HELD.value


def test_deterministic_baseline_can_promote_via_canary(session: Session) -> None:
    cfg = Settings(experiment_008_lab=True, experiment_009_lab=True)
    policy = load_frozen_policy()
    out = run_offline_evaluation(
        session,
        manifest=candidate_a_deterministic_baseline(),
        policy=policy,
        settings=cfg,
    )
    assert out["state"] == ReleaseState.ELIGIBLE.value
    cand = session.scalar(
        select(ReleaseCandidate).where(
            ReleaseCandidate.candidate_id == "financial-agent-baseline-deterministic"
        )
    )
    assert cand is not None
    approval = approve_for_canary(
        session,
        candidate=cand,
        evidence_snapshot_sha256=out["snapshot_sha"],
        dataset_sha256=DS,
        policy=policy,
        approver_identity="lab-approver",
        settings=cfg,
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

    canary = start_canary_and_finish(
        session,
        candidate=cand,
        baseline=None,
        approval_id=approval.id,
        evidence_snapshot_sha256=out["snapshot_sha"],
        dataset_sha256=DS,
        run_id="test-canary-ok",
        case_ids=["A", "M"],
        repetitions=2,
        cell_runner=_runner,
        policy=policy,
        settings=cfg,
        expected_active_revision=0,
    )
    session.commit()
    assert canary.status == "PASSED"
    assert cand.state == ReleaseState.PROMOTED.value
    active = session.scalar(select(ReleaseActiveVersion))
    assert active is not None
    assert active.candidate_id == cand.candidate_id
    assert active.revision == 1


def test_canary_regression_rolls_back_to_prior_active(session: Session) -> None:
    cfg = Settings(experiment_008_lab=True, experiment_009_lab=True)
    policy = load_frozen_policy()
    from app.release_control.registry import register_candidate

    prev = register_candidate(session, candidate_a_deterministic_baseline(), policy=policy)
    set_active_version(session, candidate=prev, actor="setup", expected_revision=0)
    prev.active = True
    session.commit()
    prior_rev = 1

    out = run_offline_evaluation(
        session,
        manifest=candidate_f_canary_regression_lab(),
        policy=policy,
        settings=cfg,
    )
    cand = session.scalar(
        select(ReleaseCandidate).where(
            ReleaseCandidate.candidate_id
            == "financial-agent-candidate-canary-regression-lab"
        )
    )
    assert cand is not None
    assert out["state"] == ReleaseState.ELIGIBLE.value
    approval = approve_for_canary(
        session,
        candidate=cand,
        evidence_snapshot_sha256=out["snapshot_sha"],
        dataset_sha256=DS,
        policy=policy,
        approver_identity="lab-approver",
        settings=cfg,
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

    session.refresh(cand)
    session.refresh(prev)
    canary = start_canary_and_finish(
        session,
        candidate=cand,
        baseline=prev,
        approval_id=approval.id,
        evidence_snapshot_sha256=out["snapshot_sha"],
        dataset_sha256=DS,
        run_id="test-canary-fail",
        case_ids=["A", "L"],
        repetitions=1,
        cell_runner=_runner,
        policy=policy,
        injected_regression_case="L",
        settings=cfg,
        expected_active_revision=prior_rev,
    )
    session.commit()
    assert canary.status == "FAILED"
    assert cand.state == ReleaseState.ROLLED_BACK.value
    active = session.scalar(select(ReleaseActiveVersion))
    assert active is not None
    assert active.candidate_id == prev.candidate_id
    assert active.manifest_sha256 == prev.manifest_sha256
