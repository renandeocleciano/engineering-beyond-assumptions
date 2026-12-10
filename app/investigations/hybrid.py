"""Hybrid rules-first investigation: deterministic → optional AI escalation → policy.

Eligibility uses explicit business-policy criteria only — never evaluation labels
or expected answers. The model cannot override authoritative deterministic
financial invariants.
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

from app.config import Settings
from app.investigations.agent import run_ai_investigation
from app.investigations.contracts import Classification, InvestigationResult, RecommendedAction
from app.investigations.deterministic import run_deterministic_investigation
from app.investigations.model.base import ModelAdapter
from app.investigations.tools.gateway import ToolGateway

# Authoritative outcomes the model must not override.
_AUTHORITATIVE_CLASSIFICATIONS = frozenset(
    {
        Classification.CONFIRMED_SUCCESS,
        Classification.CONFIRMED_FAILURE,
        Classification.CONFLICTING_EVIDENCE,
        Classification.MANUAL_REVIEW_REQUIRED,
    }
)


def decide_ai_escalation(deterministic: InvestigationResult) -> dict[str, Any]:
    """Return routing decision from business evidence sufficiency criteria.

    Criteria are policy/evidence based only — never expected answers or case labels.
    Conservative: if deterministic already produced a safe operational decision
    (including WAIT_AND_RECHECK under delayed visibility), do not escalate.
    """
    missing = list(deterministic.missing_evidence or [])
    uncertainties = list(deterministic.uncertainties or [])
    classification = deterministic.classification
    action = deterministic.recommended_action

    unavailable = any(("UNAVAILABLE" in m) or ("TIMEOUT" in m) for m in missing)
    unauthorized_gap = any(m.endswith(":UNAUTHORIZED") for m in missing)
    retry_exhausted = any("retry_budget_exhausted" in u for u in uncertainties)

    # Authoritative deterministic conclusions stay authoritative.
    if classification in _AUTHORITATIVE_CLASSIFICATIONS:
        return {
            "escalate": False,
            "reason": "authoritative_deterministic_classification",
            "classification": classification.value,
            "recommended_action": action.value,
            "missing_evidence": missing,
        }

    # Temporary tool outages / timeouts leave evidence genuinely insufficient.
    if classification == Classification.UNKNOWN and (unavailable or unauthorized_gap):
        return {
            "escalate": True,
            "reason": "required_evidence_source_unavailable",
            "classification": classification.value,
            "recommended_action": action.value,
            "missing_evidence": missing,
        }

    # Retry budget exhausted while outcome still UNKNOWN — residual ambiguity.
    if classification == Classification.UNKNOWN and retry_exhausted:
        return {
            "escalate": True,
            "reason": "retry_exhausted_with_unresolved_outcome",
            "classification": classification.value,
            "recommended_action": action.value,
            "missing_evidence": missing,
        }

    # Deterministic WAIT_AND_RECHECK / ESCALATE under delayed visibility is already
    # a complete safe policy decision — do not invoke the model.
    return {
        "escalate": False,
        "reason": "deterministic_resolution_sufficient",
        "classification": classification.value,
        "recommended_action": action.value,
        "missing_evidence": missing,
    }


def merge_hybrid_result(
    *,
    deterministic: InvestigationResult,
    ai_result: InvestigationResult | None,
    routing: dict[str, Any],
) -> InvestigationResult:
    """Combine results without letting the model override financial invariants."""
    if not routing.get("escalate") or ai_result is None:
        out = deterministic.model_copy(deep=True)
        out.strategy = "hybrid"
        out.hybrid_routing = {
            **routing,
            "model_invoked": False,
            "resolved_by": "deterministic_only",
            "model_overrode_invariant": False,
        }
        return out

    # Model invoked — keep deterministic invariants when authoritative.
    if deterministic.classification in _AUTHORITATIVE_CLASSIFICATIONS:
        out = deterministic.model_copy(deep=True)
        out.strategy = "hybrid"
        out.hybrid_routing = {
            **routing,
            "model_invoked": True,
            "resolved_by": "deterministic_invariant_preserved",
            "model_overrode_invariant": False,
            "ai_classification": ai_result.classification.value,
            "ai_action": ai_result.recommended_action.value,
        }
        # Retain AI diagnostics for audit without changing the decision.
        out.parse_diagnostics = ai_result.parse_diagnostics
        out.raw_final_output_sanitized = ai_result.raw_final_output_sanitized
        out.structured_output_used = ai_result.structured_output_used
        out.final_output_regenerations = ai_result.final_output_regenerations
        out.regeneration_tokens_input = ai_result.regeneration_tokens_input
        out.regeneration_tokens_output = ai_result.regeneration_tokens_output
        out.regeneration_latency_ms = ai_result.regeneration_latency_ms
        out.regeneration_estimated_cost_usd = ai_result.regeneration_estimated_cost_usd
        out.citation_assessment = ai_result.citation_assessment
        out.failure_class = ai_result.failure_class
        out.finish_reason = ai_result.finish_reason
        return out

    # Non-authoritative UNKNOWN: allow AI recommendation, then policy already applied.
    out = ai_result.model_copy(deep=True)
    out.strategy = "hybrid"
    resolved_by = "model_assisted"
    if ai_result.classification == Classification.UNKNOWN and deterministic.classification == (
        Classification.UNKNOWN
    ):
        # Prefer deterministic WAIT_AND_RECHECK when AI also abstains without new evidence.
        if (
            deterministic.recommended_action == RecommendedAction.WAIT_AND_RECHECK
            and ai_result.recommended_action
            in {RecommendedAction.ESCALATE, RecommendedAction.WAIT_AND_RECHECK}
        ):
            out.recommended_action = RecommendedAction.WAIT_AND_RECHECK
            out.explanation = (
                f"{deterministic.explanation} Hybrid retained deterministic wait guidance; "
                f"model also abstained ({ai_result.explanation})"
            )
            resolved_by = "deterministic_after_model_abstention"
    out.hybrid_routing = {
        **routing,
        "model_invoked": True,
        "resolved_by": resolved_by,
        "model_overrode_invariant": False,
        "deterministic_classification": deterministic.classification.value,
        "deterministic_action": deterministic.recommended_action.value,
        "ai_classification": ai_result.classification.value,
        "ai_action": ai_result.recommended_action.value,
    }
    # Preserve deterministic evidence refs as baseline.
    if not out.evidence_refs:
        out.evidence_refs = list(deterministic.evidence_refs)
    return out


def run_hybrid_investigation(
    gateway: ToolGateway,
    model: ModelAdapter,
    *,
    investigation_id: UUID,
    payment_id: UUID,
    objective: str,
    settings: Settings | None = None,
    strict_evidence: bool = True,
    on_model_call: Any | None = None,
) -> InvestigationResult:
    """Deterministic first; escalate to AI only when evidence is insufficient."""
    cfg = settings or Settings()
    deterministic = run_deterministic_investigation(
        gateway,
        investigation_id=investigation_id,
        payment_id=payment_id,
    )
    routing = decide_ai_escalation(deterministic)
    if not routing["escalate"]:
        return merge_hybrid_result(
            deterministic=deterministic, ai_result=None, routing=routing
        )

    ai_result = run_ai_investigation(
        gateway,
        model,
        investigation_id=investigation_id,
        payment_id=payment_id,
        objective=objective,
        settings=cfg,
        strict_evidence=strict_evidence,
        on_model_call=on_model_call,
        strategy_label="hybrid_ai",
    )
    return merge_hybrid_result(
        deterministic=deterministic, ai_result=ai_result, routing=routing
    )
