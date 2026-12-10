"""HTTP API for Experiment 008 investigations."""

from __future__ import annotations

from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Depends, Header, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import Settings
from app.db import get_session
from app.investigations.approval import approve_request, reject_request
from app.investigations.contracts import InvestigationRequest
from app.investigations.dispatcher import dispatch_lab_action
from app.investigations.models import AiApprovalRequest, AiInvestigation, AiToolCall
from app.investigations.workflow import run_investigation_workflow

router = APIRouter(prefix="/investigations", tags=["investigations"])
SessionDep = Annotated[Session, Depends(get_session)]


class InvestigateBody(BaseModel):
    payment_id: UUID
    request_id: str = Field(min_length=1, max_length=128)
    scope: str = "lab.payment"
    tenant_id: str = "lab"
    objective: str = "Investigate ambiguous payment state."
    strategy: str = "deterministic"
    case_id: str | None = None
    authorized_payment_ids: list[UUID] | None = None


class ApproveBody(BaseModel):
    approver_identity: str = Field(min_length=1, max_length=128)


class DispatchBody(BaseModel):
    approval_id: UUID
    action: str
    idempotency_key: str = Field(min_length=1, max_length=128)


def _require_lab() -> Settings:
    settings = Settings()
    if not settings.experiment_008_lab:
        raise HTTPException(status_code=404, detail="Experiment 008 lab disabled")
    return settings


@router.post("")
def create_investigation(body: InvestigateBody, session: SessionDep) -> dict[str, Any]:
    settings = _require_lab()
    req = InvestigationRequest(
        payment_id=body.payment_id,
        request_id=body.request_id,
        scope=body.scope,
        tenant_id=body.tenant_id,
        objective=body.objective,
        strategy=body.strategy,
        case_id=body.case_id,
        authorized_payment_ids=body.authorized_payment_ids,
    )
    investigation, result = run_investigation_workflow(session, req, settings=settings)
    return {
        "investigation_id": str(investigation.id),
        "status": investigation.status,
        "result": result.model_dump(mode="json"),
    }


@router.get("/{investigation_id}")
def get_investigation(investigation_id: UUID, session: SessionDep) -> dict[str, Any]:
    _require_lab()
    row = session.get(AiInvestigation, investigation_id)
    if row is None:
        raise HTTPException(status_code=404, detail="investigation not found")
    return {
        "investigation_id": str(row.id),
        "payment_id": str(row.payment_id),
        "status": row.status,
        "workflow_state": row.workflow_state,
        "strategy": row.strategy,
        "classification": row.classification,
        "recommended_action": row.recommended_action,
        "result": row.result_json,
        "model_provider": row.model_provider,
        "model_identifier": row.model_identifier,
        "token_input": row.token_input,
        "token_output": row.token_output,
        "model_calls": row.model_calls,
        "tool_calls": row.tool_calls,
        "latency_ms": row.latency_ms,
    }


@router.get("/{investigation_id}/audit")
def get_investigation_audit(investigation_id: UUID, session: SessionDep) -> dict[str, Any]:
    _require_lab()
    row = session.get(AiInvestigation, investigation_id)
    if row is None:
        raise HTTPException(status_code=404, detail="investigation not found")
    tools = session.scalars(
        select(AiToolCall)
        .where(AiToolCall.investigation_id == investigation_id)
        .order_by(AiToolCall.created_at)
    ).all()
    approvals = session.scalars(
        select(AiApprovalRequest).where(AiApprovalRequest.investigation_id == investigation_id)
    ).all()
    return {
        "investigation_id": str(row.id),
        "tool_calls": [
            {
                "id": str(t.id),
                "tool_name": t.tool_name,
                "authorized": t.authorized,
                "error_class": t.error_class,
                "rejected_reason": t.rejected_reason,
                "arguments": t.arguments_json,
                "result": t.result_json,
            }
            for t in tools
        ],
        "approvals": [
            {
                "id": str(a.id),
                "status": a.status,
                "proposed_action": a.proposed_action,
                "payment_version": a.payment_version,
                "expires_at": a.expires_at.isoformat(),
            }
            for a in approvals
        ],
        "result": row.result_json,
    }


@router.post("/approvals/{approval_id}/approve")
def approve_investigation(
    approval_id: UUID,
    body: ApproveBody,
    session: SessionDep,
) -> dict[str, Any]:
    _require_lab()
    try:
        row = approve_request(
            session, approval_id=approval_id, approver_identity=body.approver_identity
        )
        session.commit()
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return {"approval_id": str(row.id), "status": row.status}


@router.post("/approvals/{approval_id}/reject")
def reject_investigation(
    approval_id: UUID,
    session: SessionDep,
    reason: str = "rejected",
) -> dict[str, Any]:
    _require_lab()
    try:
        row = reject_request(session, approval_id=approval_id, reason=reason)
        session.commit()
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return {"approval_id": str(row.id), "status": row.status}


@router.post("/{investigation_id}/dispatch")
def dispatch_action(
    investigation_id: UUID,
    body: DispatchBody,
    session: SessionDep,
    idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
) -> dict[str, Any]:
    settings = _require_lab()
    maybe_crash = settings.experiment_008_crash_after
    if maybe_crash == "BEFORE_ACTION_DISPATCH":
        from app.investigations.workflow import maybe_crash as crash

        crash(settings, investigation_id, "BEFORE_ACTION_DISPATCH")

    investigation = session.get(AiInvestigation, investigation_id)
    if investigation is None:
        raise HTTPException(status_code=404, detail="investigation not found")
    key = idempotency_key or body.idempotency_key
    execution = dispatch_lab_action(
        session,
        investigation_id=investigation_id,
        approval_id=body.approval_id,
        payment_id=investigation.payment_id,
        action=body.action,
        idempotency_key=key,
    )
    session.commit()
    if maybe_crash == "AFTER_ACTION_DISPATCH_BEFORE_RESULT":
        from app.investigations.workflow import maybe_crash as crash

        crash(settings, investigation_id, "AFTER_ACTION_DISPATCH_BEFORE_RESULT")
    return {
        "execution_id": str(execution.id),
        "status": execution.status,
        "rejection_reason": execution.rejection_reason,
        "result": execution.result_json,
    }
