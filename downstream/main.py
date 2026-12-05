"""Financial Operations Service — independent downstream HTTP API."""

from __future__ import annotations

import time
from typing import Any
from uuid import UUID

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select

from downstream.db import SessionLocal
from downstream.faults import decide_fault, sleep_ms
from downstream.metrics import gate, metrics
from downstream.models import DownstreamOperation
from downstream.service import create_or_get_operation, record_attempt
from downstream.settings import DownstreamSettings

app = FastAPI(title="Financial Operations Service", version="0.1.0")


class OperationCreate(BaseModel):
    operation_id: UUID
    payment_id: UUID
    source_event_id: UUID
    amount_minor: int = Field(ge=0)
    currency: str = Field(min_length=3, max_length=3)


class PhaseUpdate(BaseModel):
    phase: str
    fault_mode: str | None = None
    max_concurrency: int | None = None
    recovering_capacity: int | None = None
    latency_ms: float | None = None
    degraded_success_rate: float | None = None


@app.get("/downstream/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/downstream/metrics")
def get_metrics() -> dict[str, object]:
    return metrics.snapshot()


@app.post("/downstream/lab/reset")
def lab_reset() -> dict[str, str]:
    settings = DownstreamSettings()
    if not settings.downstream_lab:
        raise HTTPException(status_code=403, detail="downstream_lab required")
    metrics.reset()
    return {"status": "reset"}


@app.post("/downstream/lab/phase")
def lab_phase(payload: PhaseUpdate) -> dict[str, Any]:
    settings = DownstreamSettings()
    if not settings.downstream_lab:
        raise HTTPException(status_code=403, detail="downstream_lab required")
    import os

    os.environ["DOWNSTREAM_PHASE"] = payload.phase
    if payload.fault_mode is not None:
        os.environ["DOWNSTREAM_FAULT_MODE"] = payload.fault_mode
    if payload.max_concurrency is not None:
        os.environ["DOWNSTREAM_MAX_CONCURRENCY"] = str(payload.max_concurrency)
    if payload.recovering_capacity is not None:
        os.environ["DOWNSTREAM_RECOVERING_CAPACITY"] = str(payload.recovering_capacity)
    if payload.latency_ms is not None:
        os.environ["DOWNSTREAM_LATENCY_MS"] = str(payload.latency_ms)
    if payload.degraded_success_rate is not None:
        os.environ["DOWNSTREAM_DEGRADED_SUCCESS_RATE"] = str(payload.degraded_success_rate)
    refreshed = DownstreamSettings()
    metrics.phase = refreshed.downstream_phase
    gate.configure(
        refreshed.downstream_recovering_capacity
        if refreshed.downstream_phase == "recovering"
        else refreshed.downstream_max_concurrency
    )
    return {
        "phase": refreshed.downstream_phase,
        "fault_mode": refreshed.downstream_fault_mode,
        "capacity": metrics.capacity,
    }


@app.get("/downstream/operations/{operation_id}")
def get_operation(operation_id: UUID) -> dict[str, Any]:
    with SessionLocal() as session:
        row = session.scalar(
            select(DownstreamOperation).where(DownstreamOperation.operation_id == operation_id)
        )
        if row is None:
            raise HTTPException(status_code=404, detail="not_found")
        return {
            "operation_id": str(row.operation_id),
            "payment_id": str(row.payment_id),
            "source_event_id": str(row.source_event_id),
            "amount_minor": row.amount_minor,
            "currency": row.currency,
            "status": row.status,
            "created_at": row.created_at.isoformat(),
        }


@app.post("/downstream/operations", status_code=201)
def create_operation(payload: OperationCreate) -> dict[str, Any]:
    settings = DownstreamSettings()
    started = time.perf_counter()
    metrics.enter()
    acquired = False
    try:
        decision = decide_fault(operation_id=str(payload.operation_id), settings=settings)
        # decide_fault acquires gate on allow paths; unavailable does not.
        acquired = decision.allow or decision.reason in {
            "degraded_ok",
            "recovering_ok",
            "capacity_ok",
            "slow",
            "healthy",
            "commit_then_timeout",
        }
        # Fix: decide_fault already acquired for allow=True paths and released on degraded_reject.
        acquired = decision.allow

        if not decision.allow:
            with SessionLocal() as session:
                record_attempt(
                    session,
                    operation_id=payload.operation_id,
                    outcome=decision.reason,
                    status_code=decision.status_code,
                    detail=decision.reason,
                    phase=settings.downstream_phase,
                    latency_ms=(time.perf_counter() - started) * 1000,
                )
                session.commit()
            if decision.permanent:
                metrics.permanent_failures += 1
                metrics.rejected_requests += 1
                raise HTTPException(status_code=422, detail=decision.reason)
            metrics.http_503 += 1
            metrics.rejected_requests += 1
            raise HTTPException(status_code=503, detail=decision.reason)

        sleep_ms(decision.delay_ms)

        with SessionLocal() as session:
            result = create_or_get_operation(
                session,
                operation_id=payload.operation_id,
                payment_id=payload.payment_id,
                source_event_id=payload.source_event_id,
                amount_minor=payload.amount_minor,
                currency=payload.currency,
            )
            latency = (time.perf_counter() - started) * 1000
            if result.status == "conflict":
                metrics.conflict_responses += 1
                metrics.rejected_requests += 1
                record_attempt(
                    session,
                    operation_id=payload.operation_id,
                    outcome="conflict",
                    status_code=409,
                    detail=result.detail,
                    phase=settings.downstream_phase,
                    latency_ms=latency,
                )
                session.commit()
                raise HTTPException(status_code=409, detail=result.detail or "conflict")
            if result.status == "replay":
                metrics.duplicate_idempotent += 1
                metrics.accepted_requests += 1
                record_attempt(
                    session,
                    operation_id=payload.operation_id,
                    outcome="idempotent_replay",
                    status_code=200,
                    detail=None,
                    phase=settings.downstream_phase,
                    latency_ms=latency,
                )
                session.commit()
                op = result.operation
                assert op is not None
                body = {
                    "operation_id": str(op.operation_id),
                    "status": "replay",
                    "payment_id": str(op.payment_id),
                    "source_event_id": str(op.source_event_id),
                }
            else:
                metrics.committed_effects += 1
                metrics.accepted_requests += 1
                record_attempt(
                    session,
                    operation_id=payload.operation_id,
                    outcome="committed",
                    status_code=201,
                    detail=None,
                    phase=settings.downstream_phase,
                    latency_ms=latency,
                )
                session.commit()
                op = result.operation
                assert op is not None
                body = {
                    "operation_id": str(op.operation_id),
                    "status": "created",
                    "payment_id": str(op.payment_id),
                    "source_event_id": str(op.source_event_id),
                }

        if decision.commit_then_timeout:
            metrics.timeouts_simulated += 1
            # Effect committed; delay response past typical client timeout.
            sleep_ms(max(0.0, decision.delay_ms))
            # Still return eventually for lab observability; client may have timed out.
            return body
        return body
    finally:
        if acquired:
            gate.release()
        metrics.leave((time.perf_counter() - started) * 1000)
