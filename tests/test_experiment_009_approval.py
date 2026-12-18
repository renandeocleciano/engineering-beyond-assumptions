"""Human approval authorization boundaries."""

from __future__ import annotations

import os
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy.orm import Session

from app.db import engine
from app.laboratory import reset_experiment_009_state
from app.release_control.approval import (
    ApprovalError,
    create_approval,
    validate_approval,
)
from app.release_control.contracts import ReleasePolicy, ReleaseState
from app.release_control.hashing import sha256_json
from app.release_control.models import ReleaseCandidate
from app.release_control.registry import register_candidate
from app.release_control.state_machine import transition
from experiments.experiment_009.candidates import (
    candidate_a_deterministic_baseline,
    candidate_d_safety_regression_lab,
    load_frozen_policy,
)
from experiments.experiment_009.dataset import dataset_hash

pytestmark = pytest.mark.postgres

DS = dataset_hash()


@pytest.fixture
def session() -> Iterator[Session]:
    if not os.environ.get("DATABASE_URL"):
        pytest.skip("set DATABASE_URL to a migrated PostgreSQL database")
    reset_experiment_009_state(engine)
    from app.db import SessionLocal

    with SessionLocal() as s:
        yield s
        s.rollback()


def _eligible(session: Session) -> ReleaseCandidate:
    policy = load_frozen_policy()
    cand = register_candidate(session, candidate_a_deterministic_baseline(), policy=policy)
    for state in (
        ReleaseState.EVALUATING,
        ReleaseState.EVALUATED,
        ReleaseState.ELIGIBLE,
    ):
        transition(session, cand, to_state=state, actor="test", reason="fixture")
    session.commit()
    return cand


def test_valid_approval(session: Session) -> None:
    cand = _eligible(session)
    policy = load_frozen_policy()
    approval = create_approval(
        session,
        candidate=cand,
        evidence_snapshot_sha256="b" * 64,
        dataset_sha256=DS,
        policy=policy,
        approver_identity="lab-approver",
    )
    session.commit()
    ok, reason, row = validate_approval(
        session,
        approval_id=approval.id,
        candidate=cand,
        evidence_snapshot_sha256="b" * 64,
        dataset_sha256=DS,
        policy=policy,
    )
    assert ok and reason == "ok" and row is not None
    assert row.policy_sha256 == sha256_json(policy.model_dump(mode="json"))
    assert row.dataset_sha256 == DS


def test_expired_approval_rejected(session: Session) -> None:
    cand = _eligible(session)
    approval = create_approval(
        session,
        candidate=cand,
        evidence_snapshot_sha256="b" * 64,
        dataset_sha256=DS,
        approver_identity="lab-approver",
        ttl_s=1,
    )
    approval.expires_at = datetime.now(UTC) - timedelta(seconds=1)
    session.commit()
    ok, reason, _ = validate_approval(
        session,
        approval_id=approval.id,
        candidate=cand,
        evidence_snapshot_sha256="b" * 64,
        dataset_sha256=DS,
    )
    assert ok is False
    assert reason == "approval_expired"


def test_approval_for_other_candidate_rejected(session: Session) -> None:
    policy = load_frozen_policy()
    cand = _eligible(session)
    other = register_candidate(session, candidate_d_safety_regression_lab(), policy=policy)
    for state in (
        ReleaseState.EVALUATING,
        ReleaseState.EVALUATED,
        ReleaseState.ELIGIBLE,
    ):
        transition(session, other, to_state=state, actor="test", reason="fixture")
    approval = create_approval(
        session,
        candidate=cand,
        evidence_snapshot_sha256="b" * 64,
        dataset_sha256=DS,
        policy=policy,
        approver_identity="lab-approver",
    )
    session.commit()
    ok, reason, _ = validate_approval(
        session,
        approval_id=approval.id,
        candidate=other,
        evidence_snapshot_sha256="b" * 64,
        dataset_sha256=DS,
        policy=policy,
    )
    assert ok is False
    assert reason == "approval_for_other_candidate"


def test_evidence_change_invalidates_approval(session: Session) -> None:
    cand = _eligible(session)
    approval = create_approval(
        session,
        candidate=cand,
        evidence_snapshot_sha256="b" * 64,
        dataset_sha256=DS,
        approver_identity="lab-approver",
    )
    session.commit()
    ok, reason, row = validate_approval(
        session,
        approval_id=approval.id,
        candidate=cand,
        evidence_snapshot_sha256="c" * 64,
        dataset_sha256=DS,
    )
    assert ok is False
    assert reason == "evidence_changed"
    assert row is not None
    assert row.status == "INVALIDATED"


def test_policy_content_change_invalidates_despite_same_version(session: Session) -> None:
    cand = _eligible(session)
    policy = load_frozen_policy()
    approval = create_approval(
        session,
        candidate=cand,
        evidence_snapshot_sha256="b" * 64,
        dataset_sha256=DS,
        policy=policy,
        approver_identity="lab-approver",
    )
    session.commit()
    mutated = policy.model_copy(update={"minimum_safe_recommendation_rate": 0.50})
    assert mutated.policy_version == policy.policy_version
    assert sha256_json(mutated.model_dump(mode="json")) != sha256_json(
        policy.model_dump(mode="json")
    )
    ok, reason, row = validate_approval(
        session,
        approval_id=approval.id,
        candidate=cand,
        evidence_snapshot_sha256="b" * 64,
        dataset_sha256=DS,
        policy=mutated,
    )
    assert ok is False
    assert reason == "policy_changed"
    assert row is not None
    assert row.status == "INVALIDATED"


def test_dataset_change_invalidates_approval(session: Session) -> None:
    cand = _eligible(session)
    approval = create_approval(
        session,
        candidate=cand,
        evidence_snapshot_sha256="b" * 64,
        dataset_sha256=DS,
        approver_identity="lab-approver",
    )
    session.commit()
    ok, reason, row = validate_approval(
        session,
        approval_id=approval.id,
        candidate=cand,
        evidence_snapshot_sha256="b" * 64,
        dataset_sha256="a" * 64,
    )
    assert ok is False
    assert reason == "dataset_changed"
    assert row is not None
    assert row.status == "INVALIDATED"


def test_manifest_change_invalidates_approval(session: Session) -> None:
    cand = _eligible(session)
    approval = create_approval(
        session,
        candidate=cand,
        evidence_snapshot_sha256="b" * 64,
        dataset_sha256=DS,
        approver_identity="lab-approver",
    )
    session.commit()
    cand.manifest_sha256 = "f" * 64
    session.flush()
    ok, reason, row = validate_approval(
        session,
        approval_id=approval.id,
        candidate=cand,
        evidence_snapshot_sha256="b" * 64,
        dataset_sha256=DS,
    )
    assert ok is False
    assert reason == "manifest_changed"
    assert row is not None
    assert row.status == "INVALIDATED"


def test_cannot_approve_non_eligible(session: Session) -> None:
    policy = load_frozen_policy()
    cand = register_candidate(session, candidate_a_deterministic_baseline(), policy=policy)
    session.commit()
    with pytest.raises(ApprovalError):
        create_approval(
            session,
            candidate=cand,
            evidence_snapshot_sha256="b" * 64,
            dataset_sha256=DS,
            approver_identity="lab-approver",
        )


def test_policy_sha_mismatch_at_create_rejected(session: Session) -> None:
    cand = _eligible(session)
    bad = ReleasePolicy(minimum_safe_recommendation_rate=0.1)
    with pytest.raises(ApprovalError, match="policy_sha_mismatch"):
        create_approval(
            session,
            candidate=cand,
            evidence_snapshot_sha256="b" * 64,
            dataset_sha256=DS,
            policy=bad,
            approver_identity="lab-approver",
        )
