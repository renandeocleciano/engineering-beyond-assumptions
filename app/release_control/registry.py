"""Candidate registration with stable manifest identity."""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.release_control.contracts import ReleaseManifest, ReleasePolicy, ReleaseState
from app.release_control.hashing import sha256_json
from app.release_control.models import ReleaseCandidate


def register_candidate(
    session: Session,
    manifest: ReleaseManifest,
    *,
    policy: ReleasePolicy,
    baseline_candidate_id: str | None = None,
) -> ReleaseCandidate:
    """Register a candidate. Identical manifests reuse the same row."""
    manifest_payload = manifest.model_dump(mode="json")
    manifest_sha = sha256_json(manifest_payload)
    policy_sha = sha256_json(policy.model_dump(mode="json"))

    existing = session.scalar(
        select(ReleaseCandidate).where(ReleaseCandidate.manifest_sha256 == manifest_sha)
    )
    if existing is not None:
        return existing

    conflict = session.scalar(
        select(ReleaseCandidate).where(
            ReleaseCandidate.candidate_id == manifest.candidate_id,
            ReleaseCandidate.candidate_version == manifest.candidate_version,
        )
    )
    if conflict is not None and conflict.manifest_sha256 != manifest_sha:
        raise ValueError(
            "candidate_id/version already registered with a different manifest hash"
        )

    row = ReleaseCandidate(
        candidate_id=manifest.candidate_id,
        candidate_version=manifest.candidate_version,
        candidate_kind=manifest.candidate_kind.value,
        state=ReleaseState.REGISTERED.value,
        manifest_json=manifest_payload,
        manifest_sha256=manifest_sha,
        policy_version=policy.policy_version,
        policy_sha256=policy_sha,
        baseline_candidate_id=baseline_candidate_id,
        lab_only=manifest.lab_only,
        active=False,
    )
    session.add(row)
    session.flush()
    return row
