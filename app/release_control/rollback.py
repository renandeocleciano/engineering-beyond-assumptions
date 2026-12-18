"""Rollback restores prior approved configuration — not financial effects."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import Settings
from app.release_control.contracts import ReleaseState
from app.release_control.faults import maybe_crash
from app.release_control.models import (
    ReleaseActiveVersion,
    ReleaseCandidate,
    ReleaseRollback,
)
from app.release_control.state_machine import transition


class ActiveVersionConflict(ValueError):
    """Raised when a concurrent promotion loses the compare-and-swap."""


def request_and_complete_rollback(
    session: Session,
    *,
    candidate: ReleaseCandidate,
    previous: ReleaseCandidate | None,
    trigger: str,
    observed_violation: str,
    actor: str = "system",
    policy_json: dict[str, Any] | None = None,
    settings: Settings | None = None,
    expected_active_revision: int | None = None,
) -> ReleaseRollback:
    """Idempotent rollback of laboratory active version."""
    cfg = settings or Settings()
    if candidate.state not in {
        ReleaseState.CANARY.value,
        ReleaseState.PROMOTED.value,
        ReleaseState.ROLLBACK_REQUESTED.value,
    }:
        if candidate.state != ReleaseState.ROLLBACK_REQUESTED.value:
            raise ValueError(f"cannot rollback from state {candidate.state}")

    if candidate.state != ReleaseState.ROLLBACK_REQUESTED.value:
        transition(
            session,
            candidate,
            to_state=ReleaseState.ROLLBACK_REQUESTED,
            actor=actor,
            reason=trigger,
        )
        session.commit()
        session.refresh(candidate)
        maybe_crash(cfg, checkpoint="AFTER_ROLLBACK_REQUEST", release_id=candidate.id)

    # Idempotent: if already rolled back, return existing record.
    existing = session.scalars(
        select(ReleaseRollback)
        .where(ReleaseRollback.candidate_pk == candidate.id)
        .order_by(ReleaseRollback.created_at.desc())
    ).first()
    if candidate.state == ReleaseState.ROLLED_BACK.value and existing is not None:
        return existing

    transition(
        session,
        candidate,
        to_state=ReleaseState.ROLLED_BACK,
        actor=actor,
        reason=observed_violation or trigger,
    )
    candidate.active = False

    if previous is not None:
        set_active_version(
            session,
            candidate=previous,
            actor=actor,
            scope="lab.investigation",
            expected_revision=expected_active_revision,
        )
        previous.active = True

    row = ReleaseRollback(
        candidate_pk=candidate.id,
        previous_candidate_pk=previous.id if previous else None,
        trigger=trigger,
        observed_violation=observed_violation,
        policy_json=policy_json or {},
        status="COMPLETED",
        notes=(
            "Rollback restores routing/config only; it does not undo financial effects "
            "and must not be described as financial compensation."
        ),
    )
    session.add(row)
    session.flush()
    return row


def set_active_version(
    session: Session,
    *,
    candidate: ReleaseCandidate,
    actor: str,
    scope: str = "lab.investigation",
    expected_revision: int | None = None,
) -> ReleaseActiveVersion:
    """Atomically set the active release using row lock + optional revision CAS.

    When ``expected_revision`` is provided, the update succeeds only if the
    locked row still has that revision (compare-and-swap). Concurrent losers
    receive ``ActiveVersionConflict``.
    """
    row = session.scalar(
        select(ReleaseActiveVersion)
        .where(ReleaseActiveVersion.scope == scope)
        .with_for_update()
    )
    if row is None:
        if expected_revision is not None and expected_revision != 0:
            raise ActiveVersionConflict(
                f"active version missing for scope={scope}; expected revision {expected_revision}"
            )
        row = ReleaseActiveVersion(
            scope=scope,
            revision=0,
            updated_by=actor,
        )
        session.add(row)
        session.flush()

    if expected_revision is not None and int(row.revision) != int(expected_revision):
        raise ActiveVersionConflict(
            f"active version conflict for scope={scope}: "
            f"expected_revision={expected_revision} observed_revision={row.revision} "
            f"winner={row.candidate_id}:{row.candidate_version}"
        )

    row.candidate_pk = candidate.id
    row.candidate_id = candidate.candidate_id
    row.candidate_version = candidate.candidate_version
    row.manifest_sha256 = candidate.manifest_sha256
    row.revision = int(row.revision) + 1
    row.updated_at = datetime.now(UTC)
    row.updated_by = actor
    session.flush()
    return row


def get_active_version(
    session: Session, *, scope: str = "lab.investigation"
) -> ReleaseActiveVersion | None:
    return session.scalar(
        select(ReleaseActiveVersion).where(ReleaseActiveVersion.scope == scope)
    )


def promote_with_cas(
    session: Session,
    *,
    candidate: ReleaseCandidate,
    previous: ReleaseCandidate | None,
    actor: str,
    expected_revision: int,
    scope: str = "lab.investigation",
) -> ReleaseActiveVersion:
    """Promote candidate to active using CAS against expected_revision.

    Idempotent when the locked active row already points at this candidate's
    manifest: returns without bumping revision. A stale loser still cannot
    overwrite a different winner.
    """
    row = session.scalar(
        select(ReleaseActiveVersion)
        .where(ReleaseActiveVersion.scope == scope)
        .with_for_update()
    )
    if row is not None and row.candidate_pk == candidate.id:
        # Idempotent: already active for this candidate identity.
        if row.manifest_sha256 is None:
            row.manifest_sha256 = candidate.manifest_sha256
        candidate.active = True
        if previous is not None and previous.id != candidate.id:
            previous.active = False
        session.flush()
        return row

    active = set_active_version(
        session,
        candidate=candidate,
        actor=actor,
        scope=scope,
        expected_revision=expected_revision,
    )
    candidate.active = True
    if previous is not None and previous.id != candidate.id:
        previous.active = False
    session.flush()
    return active
