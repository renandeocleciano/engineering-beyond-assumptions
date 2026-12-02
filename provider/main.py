"""HTTP API for the Experiment 005 simulated payment provider."""

from __future__ import annotations

from typing import Annotated, Any
from uuid import UUID

from fastapi import Depends, FastAPI, Header, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import delete, func, select, text
from sqlalchemy.orm import Session

from provider.db import get_provider_session
from provider.service import (
    ProviderConflict,
    ProviderPreCommitFailure,
    charge_to_dict,
    create_charge,
    get_charge,
    list_by_reference,
)
from provider.settings import ProviderSettings

app = FastAPI(title="Experiment 005 Payment Provider Simulator", version="0.1.0")
SessionDep = Annotated[Session, Depends(get_provider_session)]
_CURRENCY = Field(pattern=r"^[A-Z]{3}$")


class ChargeCreate(BaseModel):
    merchant_reference: str = Field(min_length=8, max_length=128)
    amount_minor: int = Field(gt=0)
    currency: str = _CURRENCY
    request_fingerprint: str | None = Field(default=None, max_length=64)
    # Laboratory-only override; ignored unless PROVIDER_LAB is enabled.
    fault_mode: str | None = None


class ChargeResponse(BaseModel):
    id: UUID
    merchant_reference: str
    amount_minor: int
    currency: str
    status: str
    created_at: str
    visible_at: str
    fault_mode: str | None = None
    idempotency_key: str | None = None
    idempotent_replay: bool = False


@app.get("/provider/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.post("/provider/charges", response_model=ChargeResponse, status_code=201)
def post_charge(
    payload: ChargeCreate,
    session: SessionDep,
    idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
) -> ChargeResponse:
    settings = ProviderSettings()
    try:
        charge, hints = create_charge(
            session,
            merchant_reference=payload.merchant_reference,
            amount_minor=payload.amount_minor,
            currency=payload.currency,
            idempotency_key=idempotency_key,
            request_fingerprint=payload.request_fingerprint,
            fault_override=payload.fault_mode if settings.provider_lab else None,
        )
    except ProviderPreCommitFailure as exc:
        raise HTTPException(status_code=502, detail=exc.message) from exc
    except ProviderConflict as exc:
        raise HTTPException(status_code=409, detail=exc.message) from exc

    if hints.get("transport") == "lose_response":
        # Application-level simulation of a lost/timed-out response after commit.
        # The charge is already durable. We stall past typical client timeouts.
        import time

        time.sleep(max(settings.provider_client_timeout_s * 3.0, 0.5))

    body = charge_to_dict(charge)
    return ChargeResponse(
        id=UUID(body["id"]),
        merchant_reference=body["merchant_reference"],
        amount_minor=body["amount_minor"],
        currency=body["currency"],
        status=body["status"],
        created_at=body["created_at"],
        visible_at=body["visible_at"],
        fault_mode=body["fault_mode"],
        idempotency_key=body["idempotency_key"],
        idempotent_replay=bool(hints.get("replay")),
    )


@app.get("/provider/charges/{charge_id}", response_model=ChargeResponse)
def read_charge(charge_id: UUID, session: SessionDep) -> ChargeResponse:
    charge = get_charge(session, charge_id)
    if charge is None:
        raise HTTPException(status_code=404, detail="charge not found")
    body = charge_to_dict(charge)
    return ChargeResponse(
        id=UUID(body["id"]),
        merchant_reference=body["merchant_reference"],
        amount_minor=body["amount_minor"],
        currency=body["currency"],
        status=body["status"],
        created_at=body["created_at"],
        visible_at=body["visible_at"],
        fault_mode=body["fault_mode"],
        idempotency_key=body["idempotency_key"],
    )


@app.get("/provider/charges/by-reference/{merchant_reference}")
def read_by_reference(
    merchant_reference: str,
    session: SessionDep,
    include_hidden: Annotated[bool, Query()] = False,
) -> dict[str, Any]:
    settings = ProviderSettings()
    if include_hidden and not settings.provider_lab:
        raise HTTPException(status_code=404, detail="not found")
    charges = list_by_reference(
        session,
        merchant_reference,
        include_not_yet_visible=include_hidden and settings.provider_lab,
    )
    return {
        "merchant_reference": merchant_reference,
        "count": len(charges),
        "charges": [charge_to_dict(item) for item in charges],
    }


@app.get("/lab/provider/metrics")
def lab_metrics(session: SessionDep) -> dict[str, Any]:
    settings = ProviderSettings()
    if not settings.provider_lab:
        raise HTTPException(status_code=404, detail="provider lab mode disabled")
    from provider.models import ProviderCharge as PC

    total = int(session.scalar(select(func.count()).select_from(PC)) or 0)
    return {
        "charge_count": total,
        "fault_mode": settings.provider_fault_mode,
        "enforce_idempotency": settings.provider_enforce_idempotency,
        "visibility_delay_ms": settings.provider_visibility_delay_ms,
    }


@app.post("/lab/provider/reset")
def lab_reset(session: SessionDep) -> dict[str, str]:
    settings = ProviderSettings()
    if not settings.provider_lab:
        raise HTTPException(status_code=404, detail="provider lab mode disabled")
    from provider.models import ProviderCharge as PC

    session.execute(delete(PC))
    session.commit()
    return {"status": "reset"}


@app.post("/lab/provider/configure")
def lab_configure(payload: dict[str, Any]) -> dict[str, Any]:
    """Set process env for subsequent Settings() reads in this process."""
    import os

    settings = ProviderSettings()
    if not settings.provider_lab:
        raise HTTPException(status_code=404, detail="provider lab mode disabled")
    mapping = {
        "fault_mode": "PROVIDER_FAULT_MODE",
        "fault_delay_ms": "PROVIDER_FAULT_DELAY_MS",
        "visibility_delay_ms": "PROVIDER_VISIBILITY_DELAY_MS",
        "enforce_idempotency": "PROVIDER_ENFORCE_IDEMPOTENCY",
        "client_timeout_s": "PROVIDER_CLIENT_TIMEOUT_S",
    }
    applied: dict[str, str] = {}
    for key, env_name in mapping.items():
        if key in payload and payload[key] is not None:
            if isinstance(payload[key], bool):
                value = str(payload[key]).lower()
            else:
                value = str(payload[key])
            os.environ[env_name] = value
            applied[env_name] = value
    refreshed = ProviderSettings()
    return {
        "applied": applied,
        "fault_mode": refreshed.provider_fault_mode,
        "enforce_idempotency": refreshed.provider_enforce_idempotency,
        "visibility_delay_ms": refreshed.provider_visibility_delay_ms,
    }


@app.get("/lab/provider/db-count")
def lab_db_count(session: SessionDep) -> dict[str, Any]:
    settings = ProviderSettings()
    if not settings.provider_lab:
        raise HTTPException(status_code=404, detail="provider lab mode disabled")
    from provider.models import ProviderCharge as PC

    total = int(session.scalar(select(func.count()).select_from(PC)) or 0)
    version = session.scalar(text("SHOW server_version"))
    return {"charge_count": total, "postgresql_version": version}
