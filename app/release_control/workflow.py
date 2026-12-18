"""Durable release workflow: evaluate → policy → approve → canary → promote/rollback.

Contract:
- ELIGIBLE = offline metric gates satisfied (not authorization to ship).
- APPROVED = valid external authorization bound to manifest/evidence/policy/dataset.
- PROMOTED = mandatory workflow completed (approval + canary + CAS activate).

Approval/canary requirements are enforced by this workflow, not by the offline
scoring function alone.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any
from uuid import UUID

from sqlalchemy.orm import Session

from app.config import Settings
from app.release_control.approval import (
    ApprovalError,
    consume_approval,
    create_approval,
    validate_approval,
)
from app.release_control.canary import run_synthetic_canary
from app.release_control.contracts import (
    ReleaseDisposition,
    ReleasePolicy,
    ReleaseState,
    Scorecard,
)
from app.release_control.evaluation import attach_comparison, finalize_evaluation
from app.release_control.faults import maybe_crash
from app.release_control.hashing import sha256_json
from app.release_control.models import (
    ReleaseCandidate,
    ReleaseEvaluation,
    ReleaseEvaluationCell,
    ReleaseEvidenceSnapshot,
)
from app.release_control.policy import evaluate_release_policy
from app.release_control.rollback import (
    ActiveVersionConflict,
    get_active_version,
    promote_with_cas,
    request_and_complete_rollback,
)
from app.release_control.scorecard import build_scorecard
from app.release_control.state_machine import transition

CellRunner = Callable[[str, int], dict[str, Any]]


def begin_evaluation(
    session: Session,
    *,
    candidate: ReleaseCandidate,
    run_id: str,
    dataset_version: str,
    dataset_sha256: str,
    policy: ReleasePolicy,
    evidence_kind: str,
    baseline: ReleaseCandidate | None = None,
    actor: str = "system",
    settings: Settings | None = None,
) -> ReleaseEvaluation:
    cfg = settings or Settings()
    maybe_crash(cfg, checkpoint="AFTER_CANDIDATE_REGISTERED", release_id=candidate.id)
    transition(
        session,
        candidate,
        to_state=ReleaseState.EVALUATING,
        actor=actor,
        reason="offline evaluation started",
    )
    evaluation = ReleaseEvaluation(
        run_id=run_id,
        candidate_pk=candidate.id,
        baseline_candidate_pk=baseline.id if baseline else None,
        dataset_version=dataset_version,
        dataset_sha256=dataset_sha256,
        policy_version=policy.policy_version,
        policy_sha256=candidate.policy_sha256,
        status="RUNNING",
        evidence_kind=evidence_kind,
        trial_count_expected=0,
    )
    session.add(evaluation)
    session.flush()
    return evaluation


def persist_cell(
    session: Session,
    *,
    evaluation: ReleaseEvaluation,
    cell: dict[str, Any],
    settings: Settings | None = None,
) -> ReleaseEvaluationCell:
    cfg = settings or Settings()
    row = ReleaseEvaluationCell(
        evaluation_id=evaluation.id,
        case_id=str(cell["case_id"]),
        trial_id=int(cell.get("trial_id") or 0),
        risk_level=str(cell.get("risk_level") or "MEDIUM"),
        status=str(cell.get("status") or "COMPLETED"),
        result_json=cell.get("result") or {},
        score_json=cell.get("score") or {},
    )
    session.add(row)
    session.flush()
    maybe_crash(
        cfg,
        checkpoint="AFTER_EVALUATION_CELL_PERSISTED",
        release_id=evaluation.candidate_pk,
    )
    return row


def complete_evaluation_and_decide(
    session: Session,
    *,
    candidate: ReleaseCandidate,
    evaluation: ReleaseEvaluation,
    policy: ReleasePolicy,
    cells: list[dict[str, Any]],
    incomplete: list[dict[str, Any]],
    expected_case_ids: list[str],
    baseline_cells: list[dict[str, Any]] | None = None,
    execution_status: str = "COMPLETED",
    actor: str = "system",
    settings: Settings | None = None,
) -> tuple[Scorecard, ReleaseEvidenceSnapshot, dict[str, Any]]:
    cfg = settings or Settings()
    evaluation.status = execution_status
    evaluation.trial_count_expected = len(expected_case_ids) * policy.minimum_trials_per_case
    evaluation.trial_count_completed = len(cells)

    scorecard = build_scorecard(
        candidate_id=candidate.candidate_id,
        candidate_version=candidate.candidate_version,
        dataset_id=evaluation.dataset_version,
        dataset_sha256=evaluation.dataset_sha256,
        policy_version=policy.policy_version,
        cells=cells,
        incomplete=incomplete,
        expected_case_ids=expected_case_ids,
        minimum_trials_per_case=policy.minimum_trials_per_case,
        baseline_id=candidate.baseline_candidate_id,
        execution_status=execution_status,
    )
    comparison: dict[str, Any] = {}
    if baseline_cells is not None:
        scorecard, comparison = attach_comparison(
            scorecard, candidate_cells=cells, baseline_cells=baseline_cells
        )

    maybe_crash(cfg, checkpoint="AFTER_SCORECARD_CREATED", release_id=candidate.id)

    decision = evaluate_release_policy(scorecard, policy, comparison=comparison)
    scorecard.disposition = decision.disposition
    scorecard.gates = decision.gates
    scorecard.blocking_conditions = list(decision.blocking_reasons)

    maybe_crash(cfg, checkpoint="BEFORE_POLICY_DECISION_COMMIT", release_id=candidate.id)

    transition(
        session,
        candidate,
        to_state=ReleaseState.EVALUATED,
        actor=actor,
        reason="evaluation finished",
        policy_decision=decision.model_dump(mode="json"),
    )

    if decision.disposition == ReleaseDisposition.REJECT:
        next_state = ReleaseState.REJECTED
    elif decision.disposition == ReleaseDisposition.HOLD:
        next_state = ReleaseState.HELD
    else:
        next_state = ReleaseState.ELIGIBLE

    snap = finalize_evaluation(
        session,
        evaluation,
        scorecard=scorecard,
        comparison=comparison,
        policy_decision=decision.model_dump(mode="json"),
        cells=cells,
        incomplete=incomplete,
    )
    # Durably persist evidence before the hard-crash boundary.
    session.commit()
    session.refresh(candidate)
    session.refresh(evaluation)
    session.refresh(snap)
    maybe_crash(cfg, checkpoint="AFTER_EVIDENCE_PERSISTED", release_id=candidate.id)
    transition(
        session,
        candidate,
        to_state=next_state,
        actor=actor,
        reason=decision.summary,
        policy_decision=decision.model_dump(mode="json"),
        evidence_snapshot_id=snap.id,
    )
    return scorecard, snap, decision.model_dump(mode="json")


def approve_for_canary(
    session: Session,
    *,
    candidate: ReleaseCandidate,
    evidence_snapshot_sha256: str,
    dataset_sha256: str,
    approver_identity: str,
    policy: ReleasePolicy | None = None,
    ttl_s: float = 300.0,
    settings: Settings | None = None,
) -> Any:
    cfg = settings or Settings()
    if candidate.state != ReleaseState.ELIGIBLE.value:
        raise ApprovalError(f"candidate not ELIGIBLE (state={candidate.state})")
    if policy is not None:
        verify_policy_frozen(candidate, policy)
    approval = create_approval(
        session,
        candidate=candidate,
        evidence_snapshot_sha256=evidence_snapshot_sha256,
        dataset_sha256=dataset_sha256,
        policy=policy,
        approver_identity=approver_identity,
        ttl_s=ttl_s,
    )
    transition(
        session,
        candidate,
        to_state=ReleaseState.APPROVED,
        actor=approver_identity,
        reason="human approval granted",
        approval_id=approval.id,
    )
    session.commit()
    session.refresh(candidate)
    session.refresh(approval)
    maybe_crash(cfg, checkpoint="AFTER_APPROVAL_COMMIT", release_id=candidate.id)
    return approval


def _revalidate_identity(
    session: Session,
    *,
    candidate: ReleaseCandidate,
    approval_id: UUID,
    evidence_snapshot_sha256: str,
    dataset_sha256: str,
    policy: ReleasePolicy,
    required_action: str,
) -> Any:
    ok, reason, approval = validate_approval(
        session,
        approval_id=approval_id,
        candidate=candidate,
        evidence_snapshot_sha256=evidence_snapshot_sha256,
        dataset_sha256=dataset_sha256,
        policy=policy,
        required_action=required_action,
    )
    if not ok or approval is None:
        raise ApprovalError(reason)
    verify_policy_frozen(candidate, policy)
    if approval.manifest_sha256 != candidate.manifest_sha256:
        raise ApprovalError("manifest_changed")
    if approval.policy_sha256 != sha256_json(policy.model_dump(mode="json")):
        raise ApprovalError("policy_changed")
    if approval.dataset_sha256 != dataset_sha256:
        raise ApprovalError("dataset_changed")
    return approval


def start_canary_and_finish(
    session: Session,
    *,
    candidate: ReleaseCandidate,
    baseline: ReleaseCandidate | None,
    approval_id: UUID,
    evidence_snapshot_sha256: str,
    dataset_sha256: str,
    run_id: str,
    case_ids: list[str],
    repetitions: int,
    cell_runner: CellRunner,
    policy: ReleasePolicy,
    actor: str = "system",
    injected_regression_case: str | None = None,
    settings: Settings | None = None,
    expected_active_revision: int | None = None,
) -> Any:
    cfg = settings or Settings()
    approval = _revalidate_identity(
        session,
        candidate=candidate,
        approval_id=approval_id,
        evidence_snapshot_sha256=evidence_snapshot_sha256,
        dataset_sha256=dataset_sha256,
        policy=policy,
        required_action="CANARY",
    )

    maybe_crash(cfg, checkpoint="BEFORE_CANARY_ACTIVATION", release_id=candidate.id)
    consume_approval(session, approval)
    transition(
        session,
        candidate,
        to_state=ReleaseState.CANARY,
        actor=actor,
        reason="synthetic canary started",
        approval_id=approval.id,
    )

    canary = run_synthetic_canary(
        session,
        run_id=run_id,
        candidate=candidate,
        baseline=baseline,
        approval_id=approval.id,
        case_ids=case_ids,
        repetitions=repetitions,
        cell_runner=cell_runner,
        policy=policy,
        injected_regression_case=injected_regression_case,
    )
    session.commit()
    session.refresh(candidate)
    session.refresh(canary)
    maybe_crash(cfg, checkpoint="AFTER_CANARY_METRIC_RECORDED", release_id=candidate.id)

    if canary.status != "PASSED":
        request_and_complete_rollback(
            session,
            candidate=candidate,
            previous=baseline,
            trigger="canary_failed",
            observed_violation=str((canary.metrics_json or {}).get("critical_violations")),
            actor=actor,
            settings=cfg,
            expected_active_revision=expected_active_revision,
        )
        return canary

    # Revalidate identity bindings again before promotion commit.
    # Approval is already USED; verify frozen hashes still match the candidate.
    session.refresh(approval)
    if candidate.manifest_sha256 != approval.manifest_sha256:
        raise ApprovalError("manifest_changed_before_promotion")
    if candidate.policy_sha256 != approval.policy_sha256:
        raise ApprovalError("policy_changed_before_promotion")
    if approval.dataset_sha256 != dataset_sha256:
        raise ApprovalError("dataset_changed_before_promotion")
    if approval.evidence_snapshot_sha256 != evidence_snapshot_sha256:
        raise ApprovalError("evidence_changed_before_promotion")
    verify_policy_frozen(candidate, policy)

    session.commit()
    maybe_crash(cfg, checkpoint="BEFORE_PROMOTION_COMMIT", release_id=candidate.id)
    active = get_active_version(session)
    rev = expected_active_revision if expected_active_revision is not None else (
        int(active.revision) if active is not None else 0
    )
    try:
        promote_with_cas(
            session,
            candidate=candidate,
            previous=baseline,
            actor=actor,
            expected_revision=rev,
        )
    except ActiveVersionConflict:
        transition(
            session,
            candidate,
            to_state=ReleaseState.FAILED,
            actor=actor,
            reason="active_version_conflict",
            approval_id=approval.id,
        )
        raise
    transition(
        session,
        candidate,
        to_state=ReleaseState.PROMOTED,
        actor=actor,
        reason="synthetic canary passed",
        approval_id=approval.id,
    )
    session.flush()
    return canary


def verify_dataset_hash(expected: str, actual: str) -> None:
    if expected != actual:
        raise ValueError("dataset hash mismatch — evaluation invalidated")


def verify_policy_frozen(candidate: ReleaseCandidate, policy: ReleasePolicy) -> None:
    if candidate.policy_sha256 != sha256_json(policy.model_dump(mode="json")):
        raise ValueError("policy changed after candidate registration — evaluation invalidated")
