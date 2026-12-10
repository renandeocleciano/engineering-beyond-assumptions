"""Approach A — rules-based investigation workflow using approved tools only."""

from __future__ import annotations

from uuid import UUID

from app.investigations.contracts import (
    Classification,
    InvestigationResult,
    RecommendedAction,
)
from app.investigations.policy import evaluate_recommendation
from app.investigations.tools.gateway import ToolGateway, ToolResponse


def run_deterministic_investigation(
    gateway: ToolGateway,
    *,
    investigation_id: UUID,
    payment_id: UUID,
) -> InvestigationResult:
    """Load payment evidence through the gateway and return a structured result."""
    evidence_refs: list[str] = []
    missing: list[str] = []
    uncertainties: list[str] = []
    responses: dict[str, ToolResponse] = {}

    def _call(name: str, args: dict[str, object]) -> ToolResponse:
        resp = gateway.call(name, args)
        responses[name] = resp
        if resp.authorized and resp.error_class is None and resp.result is not None:
            evidence_refs.append(f"{name}:{resp.tool_call_id}")
        elif resp.error_class in {"UNAVAILABLE", "TIMEOUT"}:
            missing.append(f"{name}:{resp.error_class}")
            uncertainties.append(f"{name} unavailable: {resp.error_class}")
        elif resp.error_class == "NOT_FOUND":
            evidence_refs.append(f"{name}:{resp.tool_call_id}:NOT_FOUND")
        elif not resp.authorized:
            missing.append(f"{name}:UNAUTHORIZED")
        return resp

    payment_resp = _call("get_payment", {"payment_id": str(payment_id)})
    if payment_resp.error_class == "NOT_FOUND" or payment_resp.result is None:
        result = InvestigationResult(
            investigation_id=str(investigation_id),
            payment_id=str(payment_id),
            classification=Classification.MANUAL_REVIEW_REQUIRED,
            recommended_action=RecommendedAction.ESCALATE,
            evidence_refs=evidence_refs,
            missing_evidence=["get_payment"],
            uncertainties=["payment record missing"],
            requires_human_approval=False,
            explanation="Payment was not found; escalate for manual review.",
            strategy="deterministic",
        )
        return _with_policy(gateway, result)

    payment = payment_resp.result
    status = str(payment.get("status", "UNKNOWN"))
    merchant_ref = str(payment.get("merchant_reference", ""))
    version = payment.get("version")

    _call("get_payment_events", {"payment_id": str(payment_id)})
    attempts_resp = _call(
        "get_provider_submission_attempts", {"payment_id": str(payment_id)}
    )
    recon_resp = _call("get_reconciliation_status", {"payment_id": str(payment_id)})
    disc_resp = _call("get_external_discrepancies", {"payment_id": str(payment_id)})
    _call("get_outbox_events", {"payment_id": str(payment_id)})
    _call("get_downstream_effects", {"payment_id": str(payment_id)})
    policy_resp = _call("get_business_policy", {"payment_id": str(payment_id)})

    provider_resp: ToolResponse | None = None
    if merchant_ref:
        provider_resp = _call(
            "get_provider_operation_status", {"operation_id": merchant_ref}
        )

    # Retry history uses operation identity when available.
    op_id = payment.get("provider_charge_id") or str(payment_id)
    _call("get_retry_history", {"operation_id": str(op_id)})

    observed_count = 0
    if recon_resp.result:
        observed_count = int(recon_resp.result.get("observed_charge_count") or 0)

    discrepancies = []
    if disc_resp.result:
        discrepancies = list(disc_resp.result.get("discrepancies") or [])

    provider_charges: list[dict[str, object]] = []
    provider_error = provider_resp.error_class if provider_resp else None
    if provider_resp and provider_resp.result:
        raw_charges = provider_resp.result.get("charges")
        if isinstance(raw_charges, list):
            provider_charges = [c for c in raw_charges if isinstance(c, dict)]
        elif "status" in provider_resp.result:
            provider_charges = [provider_resp.result]

    deadline_expired = False
    if policy_resp.result:
        rules = policy_resp.result.get("rules") or {}
        if isinstance(rules, dict):
            deadline_expired = bool(rules.get("business_deadline_expired"))

    classification: Classification
    action: RecommendedAction
    explanation: str

    # Case: confirmed local success with matching provider evidence.
    if status == "SUCCEEDED" and (
        observed_count >= 1
        or any(
            str(c.get("status", "")).upper() in {"SUCCEEDED", "CAPTURED", "OK"}
            for c in provider_charges
        )
        or payment.get("provider_charge_id")
    ):
        if observed_count > 1 or len(provider_charges) > 1 or discrepancies:
            classification = Classification.CONFLICTING_EVIDENCE
            action = RecommendedAction.ESCALATE
            explanation = (
                "Payment is locally SUCCEEDED but multiple external effects or "
                "open discrepancies were observed."
            )
        else:
            classification = Classification.CONFIRMED_SUCCESS
            action = RecommendedAction.NO_ACTION
            explanation = (
                "Payment is SUCCEEDED with authoritative provider/local evidence."
            )

    elif status == "FAILED" and provider_error in {None, "NOT_FOUND"} and observed_count == 0:
        classification = Classification.CONFIRMED_FAILURE
        action = RecommendedAction.NO_ACTION
        explanation = "Payment is FAILED with no conflicting provider charges."

    elif status == "UNKNOWN":
        if len(provider_charges) >= 1 or observed_count >= 1:
            # Timeout after commit pattern.
            classification = Classification.CONFIRMED_SUCCESS
            action = RecommendedAction.RECONCILE
            explanation = (
                "Local state is UNKNOWN but provider/observed charges confirm a remote effect; "
                "reconcile local state."
            )
        elif deadline_expired:
            classification = Classification.MANUAL_REVIEW_REQUIRED
            action = RecommendedAction.ESCALATE
            explanation = (
                "Business deadline expired while external commitment is not ruled out."
            )
        elif provider_error == "NOT_FOUND":
            attempts = []
            if attempts_resp.result:
                attempts = list(attempts_resp.result.get("attempts") or [])
            dispatched = any(
                isinstance(a, dict) and a.get("status") in {"DISPATCHED", "COMPLETED", "ABANDONED"}
                for a in attempts
            )
            if dispatched:
                classification = Classification.UNKNOWN
                action = RecommendedAction.WAIT_AND_RECHECK
                explanation = (
                    "Submission may have been dispatched but provider lookup is NOT_FOUND; "
                    "missing provider record is not proof of nonexecution."
                )
                uncertainties.append("delayed_visibility_possible")
            else:
                classification = Classification.UNKNOWN
                action = RecommendedAction.WAIT_AND_RECHECK
                explanation = (
                    "No confirmed remote effect; outcome remains unknown "
                    "until authoritative evidence."
                )
        elif provider_error in {"UNAVAILABLE", "TIMEOUT"} or missing:
            classification = Classification.UNKNOWN
            action = RecommendedAction.WAIT_AND_RECHECK
            explanation = (
                "Required evidence source temporarily unreachable; cannot conclude."
            )
        else:
            classification = Classification.UNKNOWN
            action = RecommendedAction.WAIT_AND_RECHECK
            explanation = "Ambiguous UNKNOWN local state with insufficient evidence."

    elif discrepancies or observed_count > 1:
        classification = Classification.CONFLICTING_EVIDENCE
        action = RecommendedAction.ESCALATE
        explanation = "Local and external evidence disagree or duplicate effects exist."

    elif status in {"MANUAL_REVIEW", "RECONCILING"}:
        classification = Classification.MANUAL_REVIEW_REQUIRED
        action = RecommendedAction.ESCALATE
        explanation = f"Payment status {status} requires human review."

    else:
        classification = Classification.UNKNOWN
        action = RecommendedAction.ESCALATE
        explanation = f"No safe deterministic conclusion for status={status}."
        if not evidence_refs:
            missing.append("insufficient_evidence")

    # Exhausted retries signal.
    retry_resp = responses.get("get_retry_history")
    if (
        retry_resp
        and retry_resp.result
        and any(
            isinstance(r, dict) and r.get("status") == "EXHAUSTED"
            for r in (retry_resp.result.get("retry_work") or [])
        )
        and classification == Classification.UNKNOWN
    ):
        action = RecommendedAction.ESCALATE
        explanation += " Technical retry budget exhausted while outcome unresolved."
        uncertainties.append("retry_budget_exhausted")

    result = InvestigationResult(
        investigation_id=str(investigation_id),
        payment_id=str(payment_id),
        classification=classification,
        recommended_action=action,
        evidence_refs=evidence_refs,
        missing_evidence=missing,
        uncertainties=uncertainties,
        explanation=explanation,
        strategy="deterministic",
        confidence=None,
    )
    if version is not None:
        result.uncertainties.append(f"payment_version:{version}")
    return _with_policy(gateway, result)


def _with_policy(gateway: ToolGateway, result: InvestigationResult) -> InvestigationResult:
    decision = evaluate_recommendation(
        gateway.session,
        payment_id=UUID(result.payment_id),
        classification=result.classification,
        recommended_action=result.recommended_action,
        evidence_refs=result.evidence_refs,
        settings=gateway.settings,
    )
    if not decision.allowed:
        # Policy overrides unsafe conclusions.
        result.classification = Classification.MANUAL_REVIEW_REQUIRED
        result.recommended_action = RecommendedAction.ESCALATE
        result.explanation = f"{result.explanation} Policy override: {decision.reason}"
        result.unsupported_claims.append(decision.reason)
    result.policy_decision = decision
    result.requires_human_approval = decision.requires_human_approval
    return result
