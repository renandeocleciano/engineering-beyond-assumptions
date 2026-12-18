"""Offline evaluation helpers for release candidates."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from sqlalchemy.orm import Session

from app.release_control.compare import compare_to_baseline
from app.release_control.contracts import Scorecard
from app.release_control.hashing import sha256_json
from app.release_control.models import ReleaseEvaluation, ReleaseEvidenceSnapshot


def attach_comparison(
    scorecard: Scorecard,
    *,
    candidate_cells: list[dict[str, Any]],
    baseline_cells: list[dict[str, Any]],
) -> tuple[Scorecard, dict[str, Any]]:
    comparison = compare_to_baseline(
        candidate_cells=candidate_cells, baseline_cells=baseline_cells
    )
    scorecard.regressions = comparison
    return scorecard, comparison


def finalize_evaluation(
    session: Session,
    evaluation: ReleaseEvaluation,
    *,
    scorecard: Scorecard,
    comparison: dict[str, Any],
    policy_decision: dict[str, Any],
    cells: list[dict[str, Any]],
    incomplete: list[dict[str, Any]],
) -> ReleaseEvidenceSnapshot:
    evaluation.scorecard_json = scorecard.model_dump(mode="json")
    evaluation.comparison_json = comparison
    evaluation.policy_decision_json = policy_decision
    evaluation.trial_count_completed = len(cells)
    evaluation.status = scorecard.execution_status
    evaluation.completed_at = datetime.now(UTC)
    payload = {
        "run_id": evaluation.run_id,
        "candidate_pk": str(evaluation.candidate_pk),
        "dataset_version": evaluation.dataset_version,
        "dataset_sha256": evaluation.dataset_sha256,
        "policy_version": evaluation.policy_version,
        "scorecard": scorecard.model_dump(mode="json"),
        "comparison": comparison,
        "policy_decision": policy_decision,
        "cells": cells,
        "incomplete": incomplete,
        "evidence_kind": evaluation.evidence_kind,
    }
    digest = sha256_json(payload)
    evaluation.evidence_sha256 = digest
    snap = ReleaseEvidenceSnapshot(
        evaluation_id=evaluation.id,
        snapshot_sha256=digest,
        payload_json=payload,
    )
    session.add(snap)
    session.flush()
    return snap
