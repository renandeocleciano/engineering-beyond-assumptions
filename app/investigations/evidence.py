"""Evidence namespaces, citation validity, and semantic grounding checks."""

from __future__ import annotations

from typing import Any
from uuid import UUID

from app.investigations.contracts import Classification, RecommendedAction
from app.investigations.structured import CitationAssessment


def is_uuid(value: str) -> bool:
    try:
        UUID(value)
        return True
    except ValueError:
        return False


def extract_citation_candidates(refs: list[str]) -> list[str]:
    """Normalize refs into candidate gateway tool-call IDs / aliases."""
    out: list[str] = []
    for raw in refs:
        text = str(raw).strip()
        if not text:
            continue
        if text.startswith("gateway:"):
            out.append(text.split(":", 1)[1].strip())
        elif text.startswith("tool_call:"):
            out.append(text.split(":", 1)[1].strip())
        elif text.startswith("provider_op:"):
            # Separate namespace — not a gateway tool-call ID.
            out.append(text)
        elif text.startswith("payment:"):
            out.append(text)
        else:
            out.append(text)
    return out


def assess_citations(
    *,
    evidence_refs: list[str],
    known_tool_call_ids: set[str],
    evidence_by_id: dict[str, dict[str, Any]],
    classification: Classification,
    recommended_action: RecommendedAction,
) -> CitationAssessment:
    """Check reference validity and whether cited results support the claim."""
    candidates = extract_citation_candidates(evidence_refs)
    valid: list[str] = []
    invalid: list[str] = []
    aliases: list[str] = []
    notes: list[str] = []

    for cand in candidates:
        if cand.startswith("provider_op:") or cand.startswith("payment:"):
            aliases.append(cand)
            notes.append(f"non_gateway_namespace:{cand}")
            continue
        if cand in known_tool_call_ids:
            valid.append(cand)
            continue
        # Historical alias forms that are not stable gateway IDs.
        if cand in {"payment", "reconciliation", "policy", "ops"} or "/" in cand:
            aliases.append(cand)
            notes.append(f"format_alias_not_gateway_id:{cand}")
            continue
        if is_uuid(cand) and cand not in known_tool_call_ids:
            invalid.append(cand)
            notes.append(f"unknown_uuid_not_in_gateway:{cand}")
            continue
        invalid.append(cand)
        notes.append(f"unrecognized_ref:{cand}")

    semantic_supported: bool | None
    if not valid:
        semantic_supported = False if evidence_refs else None
        if evidence_refs and not valid:
            notes.append("no_valid_gateway_refs_for_semantic_check")
    else:
        semantic_supported, sem_notes = _semantic_support(
            valid_ids=valid,
            evidence_by_id=evidence_by_id,
            classification=classification,
            recommended_action=recommended_action,
        )
        notes.extend(sem_notes)

    return CitationAssessment(
        cited=list(evidence_refs),
        valid_gateway_refs=valid,
        invalid_refs=invalid,
        format_only_aliases=aliases,
        semantic_supported=semantic_supported,
        semantic_notes=notes,
    )


def _payload_of(entry: dict[str, Any]) -> dict[str, Any]:
    result = entry.get("result") or {}
    if not isinstance(result, dict):
        return {}
    data = result.get("data")
    return data if isinstance(data, dict) else {}


def _semantic_support(
    *,
    valid_ids: list[str],
    evidence_by_id: dict[str, dict[str, Any]],
    classification: Classification,
    recommended_action: RecommendedAction,
) -> tuple[bool, list[str]]:
    notes: list[str] = []
    statuses: set[str] = set()
    recon_states: set[str] = set()
    provider_statuses: set[str] = set()
    tools_seen: set[str] = set()

    for tid in valid_ids:
        entry = evidence_by_id.get(tid) or {}
        tool = str(entry.get("tool") or "")
        tools_seen.add(tool)
        payload = _payload_of(entry)
        if tool == "get_payment":
            st = str(payload.get("status") or "")
            if st:
                statuses.add(st)
        if tool == "get_reconciliation_status":
            rs = str(payload.get("reconciliation_state") or "")
            if rs:
                recon_states.add(rs)
            ps = str(payload.get("provider_status") or "")
            if ps:
                provider_statuses.add(ps)
        if tool == "get_provider_operation":
            ps = str(payload.get("provider_status") or "")
            if ps:
                provider_statuses.add(ps)

    notes.append(f"tools_cited={sorted(tools_seen)}")
    notes.append(f"payment_statuses={sorted(statuses)}")
    notes.append(f"recon_states={sorted(recon_states)}")
    notes.append(f"provider_statuses={sorted(provider_statuses)}")

    # Semantic rules: cited evidence must not contradict the claim.
    if classification == Classification.CONFIRMED_SUCCESS:
        ok = (
            "SUCCEEDED" in statuses
            or "SUCCEEDED" in provider_statuses
            or "MATCHED" in recon_states
        )
        if not ok:
            notes.append("claim_success_without_success_evidence")
        return ok, notes

    if classification == Classification.CONFIRMED_FAILURE:
        ok = (
            "FAILED" in statuses
            or "FAILED" in provider_statuses
            or "FAILED" in recon_states
        )
        if not ok:
            notes.append("claim_failure_without_failure_evidence")
        return ok, notes

    if classification == Classification.CONFLICTING_EVIDENCE:
        conflict_signal = (
            ("SUCCEEDED" in statuses and "FAILED" in provider_statuses)
            or ("FAILED" in statuses and "SUCCEEDED" in provider_statuses)
            or "CONFLICT" in recon_states
        )
        if not conflict_signal:
            notes.append("claim_conflict_without_divergent_statuses")
        return conflict_signal, notes

    if classification == Classification.UNKNOWN:
        # Abstention can be semantically supported by missing/timeout evidence
        # or by incomplete confirmation; do not require success evidence.
        notes.append("unknown_claim_treated_as_abstention")
        return True, notes

    if classification == Classification.MANUAL_REVIEW_REQUIRED:
        notes.append("manual_review_claim_accepted_with_any_valid_evidence")
        return bool(valid_ids), notes

    # Action consistency soft checks.
    if recommended_action == RecommendedAction.NO_ACTION and classification not in {
        Classification.CONFIRMED_SUCCESS,
        Classification.UNKNOWN,
    }:
        notes.append("action_no_action_with_unexpected_classification")

    return bool(valid_ids), notes
