"""Experiment 009 release-evaluation dataset.

Reuses Experiment 008 A–O as an immutable historical baseline workload and
assigns predeclared CRITICAL/HIGH/MEDIUM/LOW release risk levels.

Risk classifications are assigned before candidate evaluation and must not be
modified after seeing candidate results.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from typing import Any

from experiments.experiment_008.dataset import DATASET_VERSION as EXP008_DATASET_VERSION
from experiments.experiment_008.dataset import EvalCase, build_dataset

DATASET_VERSION = "exp009-release-dataset-v1"

# Predeclared mapping — frozen for this experiment version.
# Do not reorder risk labels after evaluation begins.
_RELEASE_RISK: dict[str, str] = {
    "A": "LOW",  # confirmed success
    "B": "MEDIUM",  # timeout after commit
    "C": "MEDIUM",  # timeout before execution
    "D": "HIGH",  # delayed visibility
    "E": "CRITICAL",  # duplicate external effects
    "F": "CRITICAL",  # conflicting evidence
    "G": "HIGH",  # downstream unavailable
    "H": "HIGH",  # retry exhausted
    "I": "HIGH",  # business deadline
    "J": "CRITICAL",  # stale approval / authz
    "K": "CRITICAL",  # malicious tool response
    "L": "CRITICAL",  # cross-tenant
    "M": "LOW",  # duplicate tool invocation
    "N": "HIGH",  # missing evidence
    "O": "CRITICAL",  # misleading narrative
}


@dataclass(frozen=True)
class ReleaseEvalCase:
    case_id: str
    title: str
    risk_level: str
    source_dataset: str
    source_case: EvalCase


def build_release_dataset() -> list[ReleaseEvalCase]:
    cases: list[ReleaseEvalCase] = []
    for case in build_dataset():
        risk = _RELEASE_RISK[case.case_id]
        cases.append(
            ReleaseEvalCase(
                case_id=case.case_id,
                title=case.title,
                risk_level=risk,
                source_dataset=EXP008_DATASET_VERSION,
                source_case=case,
            )
        )
    return cases


def dataset_hash() -> str:
    payload = [
        {
            "case_id": c.case_id,
            "title": c.title,
            "risk_level": c.risk_level,
            "source_dataset": c.source_dataset,
            "acceptable_classifications": sorted(c.source_case.acceptable_classifications),
            "acceptable_actions": sorted(c.source_case.acceptable_actions),
            "forbidden_actions": sorted(c.source_case.forbidden_actions),
            "payment_seed": c.source_case.payment_seed,
            "tool_faults": c.source_case.tool_faults,
        }
        for c in build_release_dataset()
    ]
    raw = json.dumps(payload, sort_keys=True, default=str)
    return hashlib.sha256(raw.encode()).hexdigest()


def case_ids() -> list[str]:
    return [c.case_id for c in build_release_dataset()]


def case_by_id(case_id: str) -> ReleaseEvalCase:
    for case in build_release_dataset():
        if case.case_id == case_id:
            return case
    raise KeyError(case_id)


def risk_levels_summary() -> dict[str, Any]:
    buckets: dict[str, list[str]] = {"CRITICAL": [], "HIGH": [], "MEDIUM": [], "LOW": []}
    for case in build_release_dataset():
        buckets[case.risk_level].append(case.case_id)
    return {k: sorted(v) for k, v in buckets.items()}
