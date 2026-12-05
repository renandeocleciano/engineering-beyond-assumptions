"""HTTP client for the independent Financial Operations Service."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any
from uuid import UUID

import httpx

from consumer.settings import ConsumerSettings


@dataclass
class DownstreamCallResult:
    ok: bool
    status_code: int | None
    kind: str  # success | http_503 | timeout | permanent | conflict | network
    body: dict[str, Any] | None = None
    error: str | None = None
    ambiguous: bool = False


def call_create_operation(
    *,
    operation_id: UUID,
    payment_id: UUID,
    source_event_id: UUID,
    amount_minor: int,
    currency: str,
    base_url: str | None = None,
    timeout_s: float | None = None,
) -> DownstreamCallResult:
    settings = ConsumerSettings()
    url = (base_url or settings.downstream_base_url).rstrip("/") + "/downstream/operations"
    timeout = timeout_s if timeout_s is not None else settings.downstream_http_timeout_s
    payload = {
        "operation_id": str(operation_id),
        "payment_id": str(payment_id),
        "source_event_id": str(source_event_id),
        "amount_minor": amount_minor,
        "currency": currency,
    }
    try:
        with httpx.Client(timeout=timeout) as client:
            response = client.post(url, json=payload)
    except httpx.TimeoutException as exc:
        return DownstreamCallResult(
            ok=False,
            status_code=None,
            kind="timeout",
            error=str(exc),
            ambiguous=True,
        )
    except httpx.HTTPError as exc:
        return DownstreamCallResult(
            ok=False,
            status_code=None,
            kind="network",
            error=f"{type(exc).__name__}:{exc}",
        )

    if response.status_code in {200, 201}:
        body = response.json()
        return DownstreamCallResult(
            ok=True, status_code=response.status_code, kind="success", body=body
        )
    if response.status_code == 409:
        return DownstreamCallResult(
            ok=False, status_code=409, kind="conflict", error=response.text
        )
    if response.status_code == 422:
        return DownstreamCallResult(
            ok=False, status_code=422, kind="permanent", error=response.text
        )
    if response.status_code == 503:
        return DownstreamCallResult(
            ok=False, status_code=503, kind="http_503", error=response.text
        )
    return DownstreamCallResult(
        ok=False,
        status_code=response.status_code,
        kind="network",
        error=response.text,
    )


def lookup_operation(
    operation_id: UUID,
    *,
    base_url: str | None = None,
    timeout_s: float = 1.0,
) -> DownstreamCallResult:
    settings = ConsumerSettings()
    url = (
        (base_url or settings.downstream_base_url).rstrip("/")
        + f"/downstream/operations/{operation_id}"
    )
    try:
        with httpx.Client(timeout=timeout_s) as client:
            response = client.get(url)
    except httpx.HTTPError as exc:
        return DownstreamCallResult(
            ok=False, status_code=None, kind="network", error=str(exc), ambiguous=True
        )
    if response.status_code == 200:
        return DownstreamCallResult(
            ok=True, status_code=200, kind="success", body=response.json()
        )
    if response.status_code == 404:
        return DownstreamCallResult(ok=False, status_code=404, kind="not_found", error="not_found")
    return DownstreamCallResult(
        ok=False, status_code=response.status_code, kind="network", error=response.text
    )
