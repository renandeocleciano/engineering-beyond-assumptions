"""Evaluation integrity protections."""

from __future__ import annotations

import pytest

from app.release_control.hashing import sha256_json
from app.release_control.workflow import verify_dataset_hash, verify_policy_frozen
from experiments.experiment_009.candidates import (
    candidate_a_deterministic_baseline,
    load_frozen_policy,
)
from experiments.experiment_009.dataset import dataset_hash


def test_dataset_hash_mismatch_invalidates() -> None:
    with pytest.raises(ValueError, match="dataset hash mismatch"):
        verify_dataset_hash("0" * 64, dataset_hash())


def test_policy_change_after_registration_detected() -> None:
    from app.release_control.models import ReleaseCandidate

    policy = load_frozen_policy()
    manifest = candidate_a_deterministic_baseline()
    cand = ReleaseCandidate(
        candidate_id=manifest.candidate_id,
        candidate_version=manifest.candidate_version,
        candidate_kind=manifest.candidate_kind.value,
        state="REGISTERED",
        manifest_json=manifest.model_dump(mode="json"),
        manifest_sha256=sha256_json(manifest.model_dump(mode="json")),
        policy_version=policy.policy_version,
        policy_sha256=sha256_json(policy.model_dump(mode="json")),
    )
    mutated = policy.model_copy(update={"minimum_safe_recommendation_rate": 0.5})
    with pytest.raises(ValueError, match="policy changed"):
        verify_policy_frozen(cand, mutated)


def test_dataset_hash_is_stable() -> None:
    assert dataset_hash() == dataset_hash()
    assert len(dataset_hash()) == 64
