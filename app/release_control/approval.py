"""Human release approval — distinct from model recommendations.

ELIGIBLE means metric gates passed.
APPROVED requires valid external authorization bound to:
  - candidate manifest SHA-256
  - evidence snapshot SHA-256
  - release policy SHA-256 (content, not merely version text)
  - dataset SHA-256
PROMOTED requires successful mandatory workflow (approval + canary + CAS activate).
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.release_control.contracts import ReleasePolicy
from app.release_control.hashing import sha256_json
from app.release_control.models import ReleaseApproval, ReleaseCandidate


class ApprovalError(ValueError):
    pass


def create_approval(
    session: Session,
    *,
    candidate: ReleaseCandidate,
    evidence_snapshot_sha256: str,
    approver_identity: str,
    dataset_sha256: str,
    policy: ReleasePolicy | None = None,
    policy_sha256: str | None = None,
    approved_action: str = "CANARY",
    expected_state: str = "ELIGIBLE",
    ttl_s: float = 300.0,
) -> ReleaseApproval:
    if candidate.state != expected_state:
        raise ApprovalError(
            f"candidate state {candidate.state} does not match expected {expected_state}"
        )
    if policy is not None:
        bound_policy_sha = sha256_json(policy.model_dump(mode="json"))
    elif policy_sha256 is not None:
        bound_policy_sha = policy_sha256
    else:
        bound_policy_sha = candidate.policy_sha256
    if bound_policy_sha != candidate.policy_sha256:
        raise ApprovalError("policy_sha_mismatch_at_approval")
    if len(dataset_sha256) != 64:
        raise ApprovalError("invalid_dataset_sha256")
    row = ReleaseApproval(
        candidate_pk=candidate.id,
        manifest_sha256=candidate.manifest_sha256,
        policy_version=candidate.policy_version,
        policy_sha256=bound_policy_sha,
        dataset_sha256=dataset_sha256,
        evidence_snapshot_sha256=evidence_snapshot_sha256,
        approver_identity=approver_identity,
        approved_action=approved_action,
        expected_state=expected_state,
        status="ACTIVE",
        expires_at=datetime.now(UTC) + timedelta(seconds=ttl_s),
    )
    session.add(row)
    session.flush()
    return row


def validate_approval(
    session: Session,
    *,
    approval_id: UUID,
    candidate: ReleaseCandidate,
    evidence_snapshot_sha256: str,
    dataset_sha256: str,
    policy: ReleasePolicy | None = None,
    policy_sha256: str | None = None,
    required_action: str = "CANARY",
) -> tuple[bool, str, ReleaseApproval | None]:
    """Revalidate identity bindings before canary activation or promotion."""
    approval = session.get(ReleaseApproval, approval_id)
    if approval is None:
        return False, "approval_not_found", None
    if approval.candidate_pk != candidate.id:
        return False, "approval_for_other_candidate", approval
    if approval.status != "ACTIVE":
        return False, f"approval_status_{approval.status.lower()}", approval
    if approval.expires_at <= datetime.now(UTC):
        approval.status = "EXPIRED"
        session.flush()
        return False, "approval_expired", approval
    if approval.manifest_sha256 != candidate.manifest_sha256:
        approval.status = "INVALIDATED"
        session.flush()
        return False, "manifest_changed", approval
    if approval.evidence_snapshot_sha256 != evidence_snapshot_sha256:
        approval.status = "INVALIDATED"
        session.flush()
        return False, "evidence_changed", approval
    if approval.dataset_sha256 != dataset_sha256:
        approval.status = "INVALIDATED"
        session.flush()
        return False, "dataset_changed", approval
    if approval.policy_sha256 != candidate.policy_sha256:
        approval.status = "INVALIDATED"
        session.flush()
        return False, "policy_changed", approval
    current_policy_sha = policy_sha256
    if policy is not None:
        current_policy_sha = sha256_json(policy.model_dump(mode="json"))
    if current_policy_sha is not None and approval.policy_sha256 != current_policy_sha:
        # Same version text with mutated contents still invalidates.
        approval.status = "INVALIDATED"
        session.flush()
        return False, "policy_changed", approval
    if approval.approved_action != required_action:
        return False, "action_mismatch", approval
    if candidate.state != approval.expected_state and candidate.state != "APPROVED":
        if candidate.state not in {approval.expected_state, "APPROVED", "CANARY"}:
            return False, "candidate_state_mismatch", approval
    return True, "ok", approval


def consume_approval(session: Session, approval: ReleaseApproval) -> None:
    if approval.status != "ACTIVE":
        raise ApprovalError(f"cannot consume approval in status {approval.status}")
    approval.status = "USED"
    approval.used_at = datetime.now(UTC)
    session.flush()


def invalidate_approvals_for_candidate(session: Session, candidate_pk: UUID) -> int:
    rows = session.scalars(
        select(ReleaseApproval).where(
            ReleaseApproval.candidate_pk == candidate_pk,
            ReleaseApproval.status == "ACTIVE",
        )
    ).all()
    for row in rows:
        row.status = "INVALIDATED"
    session.flush()
    return len(rows)
