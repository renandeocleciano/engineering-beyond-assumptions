"""Manifest identity and hash integrity."""

from __future__ import annotations

import os
from collections.abc import Iterator

import pytest
from sqlalchemy.orm import Session

from app.db import SessionLocal, engine
from app.laboratory import reset_experiment_009_state
from app.release_control.hashing import sha256_json
from app.release_control.registry import register_candidate
from experiments.experiment_009.candidates import (
    candidate_a_deterministic_baseline,
    candidate_c_prompt_change,
    load_frozen_policy,
    tool_schema_payload,
)

pytestmark = pytest.mark.postgres


@pytest.fixture
def session() -> Iterator[Session]:
    if not os.environ.get("DATABASE_URL"):
        pytest.skip("set DATABASE_URL to a migrated PostgreSQL database")
    reset_experiment_009_state(engine)
    with SessionLocal() as s:
        yield s
        s.rollback()


def test_identical_manifest_reuses_identity(session: Session) -> None:
    policy = load_frozen_policy()
    m = candidate_a_deterministic_baseline()
    a = register_candidate(session, m, policy=policy)
    b = register_candidate(session, m, policy=policy)
    session.commit()
    assert a.id == b.id
    assert a.manifest_sha256 == sha256_json(m.model_dump(mode="json"))


def test_prompt_change_creates_new_candidate(session: Session) -> None:
    policy = load_frozen_policy()
    a = register_candidate(session, candidate_a_deterministic_baseline(), policy=policy)
    c = register_candidate(session, candidate_c_prompt_change(), policy=policy)
    session.commit()
    assert a.manifest_sha256 != c.manifest_sha256
    assert c.candidate_version == "v2"


def test_tool_schema_hash_stable() -> None:
    h1 = sha256_json(tool_schema_payload())
    h2 = sha256_json(tool_schema_payload())
    assert h1 == h2
    assert len(h1) == 64


def test_conflicting_manifest_same_version_rejected(session: Session) -> None:
    policy = load_frozen_policy()
    m = candidate_a_deterministic_baseline()
    register_candidate(session, m, policy=policy)
    session.commit()
    mutated = m.model_copy(update={"notes": "mutated after registration"})
    with pytest.raises(ValueError, match="different manifest hash"):
        register_candidate(session, mutated, policy=policy)
