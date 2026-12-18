"""Guarded crash checkpoints for Experiment 009 release workflows."""

from __future__ import annotations

import os
from uuid import UUID

from app.config import Settings

CRASH_CHECKPOINTS = frozenset(
    {
        "AFTER_CANDIDATE_REGISTERED",
        "AFTER_EVALUATION_CELL_PERSISTED",
        "AFTER_SCORECARD_CREATED",
        "BEFORE_POLICY_DECISION_COMMIT",
        "AFTER_EVIDENCE_PERSISTED",
        "AFTER_APPROVAL_COMMIT",
        "BEFORE_CANARY_ACTIVATION",
        "AFTER_CANARY_METRIC_RECORDED",
        "BEFORE_PROMOTION_COMMIT",
        "AFTER_ROLLBACK_REQUEST",
    }
)


def maybe_crash(
    settings: Settings,
    *,
    checkpoint: str,
    release_id: UUID | str | None = None,
) -> None:
    if not getattr(settings, "experiment_009_lab", False):
        return
    target = getattr(settings, "experiment_009_crash_after", "") or ""
    if not target or target != checkpoint:
        return
    target_id = getattr(settings, "experiment_009_crash_release_id", "") or ""
    if target_id and release_id is not None and target_id != str(release_id):
        return
    # Hard process exit for durable recovery tests.
    os._exit(33)
