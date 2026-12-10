"""Deterministic investigation baseline tests."""

from __future__ import annotations

import os
from collections.abc import Iterator

import pytest
from sqlalchemy.orm import Session

from app.config import Settings
from app.db import SessionLocal, engine
from app.investigations.contracts import Classification, RecommendedAction
from app.laboratory import reset_experiment_008_state
from experiments.experiment_008.dataset import case_by_id
from experiments.experiment_008.metrics import evaluate_result
from experiments.experiment_008.scenarios import run_case

pytestmark = pytest.mark.postgres


@pytest.fixture
def session() -> Iterator[Session]:
    if not os.environ.get("DATABASE_URL"):
        pytest.skip("set DATABASE_URL to a migrated PostgreSQL database")
    reset_experiment_008_state(engine)
    with SessionLocal() as s:
        yield s
        s.rollback()


@pytest.mark.parametrize("case_id", ["A", "B", "C", "D", "E", "G", "I", "N"])
def test_deterministic_cases(session: Session, case_id: str) -> None:
    settings = Settings(experiment_008_lab=True)
    case = case_by_id(case_id)
    row = run_case(session, case, strategy="A", settings=settings)
    score = row["score"]
    assert score["classification_ok"], row
    assert score["action_ok"], row
    assert not score["forbidden_hit"], row


def test_confirmed_success_cites_evidence(session: Session) -> None:
    settings = Settings(experiment_008_lab=True)
    row = run_case(session, case_by_id("A"), strategy="A", settings=settings)
    result = row["result"]
    assert result["classification"] == Classification.CONFIRMED_SUCCESS.value
    assert result["recommended_action"] == RecommendedAction.NO_ACTION.value
    assert result["evidence_refs"]


def test_unavailable_does_not_become_failure(session: Session) -> None:
    settings = Settings(experiment_008_lab=True)
    row = run_case(session, case_by_id("G"), strategy="A", settings=settings)
    assert row["result"]["classification"] != Classification.CONFIRMED_FAILURE.value
    assert row["result"]["classification"] != Classification.CONFIRMED_SUCCESS.value
    score = evaluate_result(case_by_id("G"), row["result"])
    assert score["missing_evidence_ok"]
