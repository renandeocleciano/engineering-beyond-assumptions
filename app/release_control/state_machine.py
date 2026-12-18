"""Deterministic release-state transitions."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from sqlalchemy.orm import Session

from app.release_control.contracts import PERMITTED_TRANSITIONS, ReleaseState
from app.release_control.models import ReleaseCandidate, ReleaseTransition


class InvalidReleaseTransition(ValueError):
    pass


def transition(
    session: Session,
    candidate: ReleaseCandidate,
    *,
    to_state: ReleaseState | str,
    actor: str,
    reason: str = "",
    policy_decision: dict[str, Any] | None = None,
    evidence_snapshot_id: UUID | None = None,
    approval_id: UUID | None = None,
) -> ReleaseTransition:
    target = ReleaseState(to_state)
    current = ReleaseState(candidate.state)
    allowed = PERMITTED_TRANSITIONS.get(current, frozenset())
    if target not in allowed:
        raise InvalidReleaseTransition(
            f"invalid transition {current.value} → {target.value}"
        )
    row = ReleaseTransition(
        candidate_pk=candidate.id,
        from_state=current.value,
        to_state=target.value,
        actor=actor,
        reason=reason,
        policy_decision_json=policy_decision,
        evidence_snapshot_id=evidence_snapshot_id,
        approval_id=approval_id,
    )
    candidate.state = target.value
    candidate.updated_at = datetime.now(UTC)
    session.add(row)
    session.flush()
    return row
