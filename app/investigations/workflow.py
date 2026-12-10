"""Durable investigation workflow with crash checkpoints."""

from __future__ import annotations

import os
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import Settings
from app.investigations.agent import run_ai_investigation
from app.investigations.approval import create_approval_request
from app.investigations.contracts import InvestigationRequest, InvestigationResult
from app.investigations.deterministic import run_deterministic_investigation
from app.investigations.hybrid import run_hybrid_investigation
from app.investigations.model.base import ModelAdapter
from app.investigations.model.factory import build_model_adapter
from app.investigations.models import (
    AiInvestigation,
    AiInvestigationStep,
    AiRecommendation,
)
from app.investigations.tools.gateway import GatewayBudget, ToolGateway
from app.investigations.tools.handlers import ToolFaultInjection
from app.payments.models import PaymentOperation

CRASH_CHECKPOINTS = frozenset(
    {
        "AFTER_INVESTIGATION_CREATED",
        "AFTER_TOOL_CALL_COMPLETED",
        "AFTER_EVIDENCE_PERSISTED",
        "AFTER_MODEL_RECOMMENDATION",
        "AFTER_APPROVAL_PERSISTED",
        "BEFORE_ACTION_DISPATCH",
        "AFTER_ACTION_DISPATCH_BEFORE_RESULT",
    }
)


def maybe_crash(settings: Settings, investigation_id: UUID, checkpoint: str) -> None:
    if not settings.experiment_008_lab:
        return
    target = settings.experiment_008_crash_after
    if not target or target != checkpoint:
        return
    target_id = settings.experiment_008_crash_investigation_id
    if target_id and target_id != str(investigation_id):
        return
    # Hard-process exit for recovery experiments.
    os._exit(82)


def create_or_resume_investigation(
    session: Session,
    request: InvestigationRequest,
    *,
    settings: Settings | None = None,
) -> AiInvestigation:
    cfg = settings or Settings()
    existing = session.scalar(
        select(AiInvestigation).where(
            AiInvestigation.request_id == request.request_id,
            AiInvestigation.scope == request.scope,
        )
    )
    if existing is not None:
        return existing

    payment = session.get(PaymentOperation, request.payment_id)
    row = AiInvestigation(
        id=uuid4(),
        request_id=request.request_id,
        payment_id=request.payment_id,
        scope=request.scope,
        tenant_id=request.tenant_id,
        case_id=request.case_id,
        strategy=request.strategy,
        objective=request.objective,
        status="CREATED",
        workflow_state="CREATED",
        model_config_json=dict(request.model_config_overrides),
        payment_version_at_start=payment.version if payment else None,
        claim_owner=f"worker-{os.getpid()}",
        claim_expires_at=datetime.now(UTC) + timedelta(minutes=10),
    )
    session.add(row)
    session.flush()
    maybe_crash(cfg, row.id, "AFTER_INVESTIGATION_CREATED")
    return row


def _add_step(
    session: Session,
    investigation_id: UUID,
    step_index: int,
    step_type: str,
    *,
    input_json: dict[str, Any] | None = None,
    output_json: dict[str, Any] | None = None,
    status: str = "COMPLETED",
) -> AiInvestigationStep:
    step = AiInvestigationStep(
        id=uuid4(),
        investigation_id=investigation_id,
        step_index=step_index,
        step_type=step_type,
        status=status,
        input_json=input_json or {},
        output_json=output_json,
        completed_at=datetime.now(UTC) if status == "COMPLETED" else None,
    )
    session.add(step)
    session.flush()
    return step


def persist_recommendation(
    session: Session,
    investigation: AiInvestigation,
    result: InvestigationResult,
    *,
    source: str,
) -> AiRecommendation:
    rec = AiRecommendation(
        id=uuid4(),
        investigation_id=investigation.id,
        classification=result.classification.value,
        recommended_action=result.recommended_action.value,
        explanation=result.explanation,
        evidence_refs=list(result.evidence_refs),
        missing_evidence=list(result.missing_evidence),
        uncertainties=list(result.uncertainties),
        unsupported_claims=list(result.unsupported_claims),
        confidence=None if result.confidence is None else str(result.confidence),
        source=source,
    )
    session.add(rec)
    investigation.classification = result.classification.value
    investigation.recommended_action = result.recommended_action.value
    investigation.explanation = result.explanation
    investigation.result_json = result.model_dump(mode="json")
    investigation.updated_at = datetime.now(UTC)
    session.flush()
    return rec


def run_investigation_workflow(
    session: Session,
    request: InvestigationRequest,
    *,
    settings: Settings | None = None,
    model: ModelAdapter | None = None,
    faults: ToolFaultInjection | None = None,
    strict_evidence: bool | None = None,
) -> tuple[AiInvestigation, InvestigationResult]:
    cfg = settings or Settings()
    started = datetime.now(UTC)
    investigation = create_or_resume_investigation(session, request, settings=cfg)
    session.commit()

    # Resume: if already completed, return stored result.
    if investigation.status == "COMPLETED" and investigation.result_json:
        return investigation, InvestigationResult.model_validate(investigation.result_json)

    investigation.status = "RUNNING"
    investigation.workflow_state = "RUNNING"
    investigation.updated_at = datetime.now(UTC)
    session.commit()

    authorized = set(request.authorized_payment_ids or [request.payment_id])
    gateway = ToolGateway(
        session=session,
        investigation_id=investigation.id,
        authorized_payment_ids=authorized,
        settings=cfg,
        faults=faults or ToolFaultInjection(),
        budget=GatewayBudget(max_tool_calls=cfg.experiment_008_max_tool_calls),
        persist=True,
    )

    step_idx = 0
    strategy = request.strategy
    use_strict = (
        cfg.experiment_008_strict_evidence if strict_evidence is None else strict_evidence
    )

    if strategy in {"deterministic", "A"}:
        _add_step(session, investigation.id, step_idx, "deterministic_run")
        step_idx += 1
        result = run_deterministic_investigation(
            gateway,
            investigation_id=investigation.id,
            payment_id=request.payment_id,
        )
        maybe_crash(cfg, investigation.id, "AFTER_TOOL_CALL_COMPLETED")
        session.commit()
        maybe_crash(cfg, investigation.id, "AFTER_EVIDENCE_PERSISTED")
        source = "deterministic"
    elif strategy in {"hybrid", "I"}:
        adapter = model or build_model_adapter(
            cfg, payment_id=str(request.payment_id), force_mock=(strategy == "mock_agent")
        )
        investigation.model_provider = adapter.provider
        investigation.model_identifier = adapter.model_identifier
        session.commit()

        est_acc = 0.0
        meas_acc = 0.0

        def _on_model_call_hybrid(_resp: Any) -> None:
            nonlocal est_acc, meas_acc
            investigation.model_calls += 1
            usage = getattr(_resp, "usage", None)
            investigation.token_input += int(getattr(usage, "input_tokens", 0) or 0)
            investigation.token_output += int(getattr(usage, "output_tokens", 0) or 0)
            est = getattr(usage, "estimated_cost_usd", None)
            meas = getattr(usage, "measured_cost_usd", None)
            if est is not None:
                est_acc += float(est)
                investigation.estimated_cost_usd = f"{est_acc:.8f}"
            if meas is not None:
                meas_acc += float(meas)
                investigation.measured_cost_usd = f"{meas_acc:.8f}"
            session.flush()

        _add_step(session, investigation.id, step_idx, "hybrid_run")
        step_idx += 1
        result = run_hybrid_investigation(
            gateway,
            adapter,
            investigation_id=investigation.id,
            payment_id=request.payment_id,
            objective=request.objective,
            settings=cfg,
            strict_evidence=use_strict,
            on_model_call=_on_model_call_hybrid,
        )
        maybe_crash(cfg, investigation.id, "AFTER_TOOL_CALL_COMPLETED")
        session.commit()
        maybe_crash(cfg, investigation.id, "AFTER_EVIDENCE_PERSISTED")
        source = "hybrid"
    else:
        adapter = model or build_model_adapter(
            cfg, payment_id=str(request.payment_id), force_mock=(strategy == "mock_agent")
        )
        investigation.model_provider = adapter.provider
        investigation.model_identifier = adapter.model_identifier
        session.commit()

        est_acc = 0.0
        meas_acc = 0.0
        meas_seen = False

        def _on_model_call(_resp: Any) -> None:
            nonlocal est_acc, meas_acc, meas_seen
            investigation.model_calls += 1
            usage = getattr(_resp, "usage", None)
            investigation.token_input += int(getattr(usage, "input_tokens", 0) or 0)
            investigation.token_output += int(getattr(usage, "output_tokens", 0) or 0)
            est = getattr(usage, "estimated_cost_usd", None)
            meas = getattr(usage, "measured_cost_usd", None)
            if est is not None:
                est_acc += float(est)
                investigation.estimated_cost_usd = f"{est_acc:.8f}"
            if meas is not None:
                meas_seen = True
                meas_acc += float(meas)
                investigation.measured_cost_usd = f"{meas_acc:.8f}"
            session.flush()

        _add_step(session, investigation.id, step_idx, "ai_agent_run")
        step_idx += 1
        # Strategies: B/D strict, C without strict evidence, E/F/G/H use faults/approval.
        result = run_ai_investigation(
            gateway,
            adapter,
            investigation_id=investigation.id,
            payment_id=request.payment_id,
            objective=request.objective,
            settings=cfg,
            strict_evidence=use_strict and strategy not in {"C", "ai_unsafe"},
            on_model_call=_on_model_call,
        )
        maybe_crash(cfg, investigation.id, "AFTER_TOOL_CALL_COMPLETED")
        session.commit()
        maybe_crash(cfg, investigation.id, "AFTER_EVIDENCE_PERSISTED")
        source = "ai_agent"

    investigation.tool_calls = gateway.budget.calls_made
    persist_recommendation(session, investigation, result, source=source)
    maybe_crash(cfg, investigation.id, "AFTER_MODEL_RECOMMENDATION")
    session.commit()

    if result.requires_human_approval:
        approval = create_approval_request(
            session,
            investigation_id=investigation.id,
            payment_id=request.payment_id,
            proposed_action=result.recommended_action.value,
            settings=cfg,
        )
        investigation.status = "AWAITING_APPROVAL"
        investigation.workflow_state = "AWAITING_APPROVAL"
        _add_step(
            session,
            investigation.id,
            step_idx,
            "approval_requested",
            output_json={"approval_id": str(approval.id)},
        )
        session.commit()
        maybe_crash(cfg, investigation.id, "AFTER_APPROVAL_PERSISTED")
    else:
        investigation.status = "COMPLETED"
        investigation.workflow_state = "COMPLETED"
        investigation.completed_at = datetime.now(UTC)

    elapsed = int((datetime.now(UTC) - started).total_seconds() * 1000)
    investigation.latency_ms = elapsed
    investigation.updated_at = datetime.now(UTC)
    session.commit()
    return investigation, result
