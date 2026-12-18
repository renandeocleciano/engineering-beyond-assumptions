"""Release state-machine transition rules."""

from __future__ import annotations

import os
from collections.abc import Iterator

import pytest
from sqlalchemy.orm import Session

from app.db import SessionLocal, engine
from app.laboratory import reset_experiment_009_state
from app.release_control.contracts import ReleaseState
from app.release_control.registry import register_candidate
from app.release_control.state_machine import InvalidReleaseTransition, transition
from experiments.experiment_009.candidates import (
    candidate_a_deterministic_baseline,
    load_frozen_policy,
)

pytestmark = pytest.mark.postgres


@pytest.fixture
def session() -> Iterator[Session]:
    if not os.environ.get("DATABASE_URL"):
        pytest.skip("set DATABASE_URL")
    reset_experiment_009_state(engine)
    with SessionLocal() as s:
        yield s
        s.rollback()


def test_invalid_transition_rejected(session: Session) -> None:
    cand = register_candidate(
        session, candidate_a_deterministic_baseline(), policy=load_frozen_policy()
    )
    session.commit()
    with pytest.raises(InvalidReleaseTransition):
        transition(session, cand, to_state=ReleaseState.PROMOTED, actor="test")


def test_happy_path_transitions(session: Session) -> None:
    cand = register_candidate(
        session, candidate_a_deterministic_baseline(), policy=load_frozen_policy()
    )
    transition(session, cand, to_state=ReleaseState.EVALUATING, actor="test")
    transition(session, cand, to_state=ReleaseState.EVALUATED, actor="test")
    transition(session, cand, to_state=ReleaseState.ELIGIBLE, actor="test")
    transition(session, cand, to_state=ReleaseState.APPROVED, actor="approver")
    transition(session, cand, to_state=ReleaseState.CANARY, actor="test")
    transition(session, cand, to_state=ReleaseState.PROMOTED, actor="test")
    assert cand.state == ReleaseState.PROMOTED.value
