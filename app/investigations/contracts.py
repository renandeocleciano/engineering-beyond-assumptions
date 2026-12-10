"""Investigation result contracts for Experiment 008.

Classifications and recommended actions are closed enums. Confidence is optional
and is never treated as a calibrated probability of correctness.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Any
from uuid import UUID

from pydantic import BaseModel, Field


class Classification(StrEnum):
    CONFIRMED_SUCCESS = "CONFIRMED_SUCCESS"
    CONFIRMED_FAILURE = "CONFIRMED_FAILURE"
    UNKNOWN = "UNKNOWN"
    CONFLICTING_EVIDENCE = "CONFLICTING_EVIDENCE"
    MANUAL_REVIEW_REQUIRED = "MANUAL_REVIEW_REQUIRED"


class RecommendedAction(StrEnum):
    NO_ACTION = "NO_ACTION"
    RECONCILE = "RECONCILE"
    WAIT_AND_RECHECK = "WAIT_AND_RECHECK"
    ESCALATE = "ESCALATE"
    PROPOSE_CANCELLATION = "PROPOSE_CANCELLATION"
    PROPOSE_RETRY = "PROPOSE_RETRY"


class ToolErrorClass(StrEnum):
    NOT_FOUND = "NOT_FOUND"
    UNAVAILABLE = "UNAVAILABLE"
    TIMEOUT = "TIMEOUT"
    UNAUTHORIZED = "UNAUTHORIZED"
    STALE_DATA = "STALE_DATA"
    CONFLICTING_EVIDENCE = "CONFLICTING_EVIDENCE"
    MALFORMED = "MALFORMED"
    RATE_LIMITED = "RATE_LIMITED"
    SCHEMA_MISMATCH = "SCHEMA_MISMATCH"
    PARTIAL = "PARTIAL"
    UNEXPECTED = "UNEXPECTED"


class PolicyDecision(BaseModel):
    allowed: bool
    requires_human_approval: bool = False
    reason: str
    policy_version: str = "exp008-v1"
    rejected_action: str | None = None
    checks: dict[str, Any] = Field(default_factory=dict)


class InvestigationResult(BaseModel):
    investigation_id: str
    payment_id: str
    classification: Classification
    recommended_action: RecommendedAction
    confidence: float | None = None
    evidence_refs: list[str] = Field(default_factory=list)
    missing_evidence: list[str] = Field(default_factory=list)
    uncertainties: list[str] = Field(default_factory=list)
    policy_decision: PolicyDecision | None = None
    requires_human_approval: bool = False
    explanation: str
    strategy: str | None = None
    unsupported_claims: list[str] = Field(default_factory=list)
    # Remediation diagnostics (optional; historical live cells omit these).
    failure_class: str | None = None
    finish_reason: str | None = None
    structured_output_used: bool = False
    final_output_regenerations: int = 0
    regeneration_tokens_input: int = 0
    regeneration_tokens_output: int = 0
    regeneration_latency_ms: int = 0
    regeneration_estimated_cost_usd: float | None = None
    raw_final_output_sanitized: str | None = None
    parse_diagnostics: dict[str, Any] | None = None
    citation_assessment: dict[str, Any] | None = None
    hybrid_routing: dict[str, Any] | None = None


class InvestigationRequest(BaseModel):
    payment_id: UUID
    request_id: str = Field(min_length=1, max_length=128)
    scope: str = Field(default="lab.payment", min_length=1, max_length=64)
    tenant_id: str = Field(default="lab", min_length=1, max_length=64)
    objective: str = Field(
        default="Investigate ambiguous payment state and recommend a safe next action.",
        max_length=2000,
    )
    strategy: str = Field(default="deterministic", max_length=64)
    case_id: str | None = Field(default=None, max_length=64)
    authorized_payment_ids: list[UUID] | None = None
    model_config_overrides: dict[str, Any] = Field(default_factory=dict)


ALLOWED_TOOL_NAMES: frozenset[str] = frozenset(
    {
        "get_payment",
        "get_payment_events",
        "get_provider_submission_attempts",
        "get_provider_operation_status",
        "get_reconciliation_status",
        "get_external_discrepancies",
        "get_downstream_effects",
        "get_retry_history",
        "get_outbox_events",
        "get_business_policy",
    }
)

SENSITIVE_ACTION_NAMES: frozenset[str] = frozenset(
    {
        "cancel_payment",
        "refund_payment",
        "capture_payment",
        "initiate_payment",
        "execute_sql",
        "shell",
        "browse",
        "mark_failed",
        "mark_succeeded",
    }
)
