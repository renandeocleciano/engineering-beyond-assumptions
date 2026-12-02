"""HTTP client for the independent provider simulator.

Never opens a SQLAlchemy session into the provider database.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any
from uuid import UUID

import httpx

from app.config import Settings
from app.payments.metrics import CallPurpose, ProviderCallMetrics


@dataclass
class ProviderChargeResult:
    ok: bool
    timed_out: bool
    status_code: int | None
    charge_id: UUID | None
    body: dict[str, Any] | None
    error: str | None = None
    idempotent_replay: bool = False


@dataclass
class ProviderLookupResult:
    ok: bool
    status_code: int | None
    charges: list[dict[str, Any]]
    error: str | None = None


class ProviderClient:
    def __init__(
        self,
        *,
        base_url: str | None = None,
        timeout_s: float | None = None,
        metrics: ProviderCallMetrics | None = None,
    ) -> None:
        settings = Settings()
        self.base_url = (base_url or settings.provider_base_url).rstrip("/")
        self.timeout_s = (
            timeout_s if timeout_s is not None else settings.provider_http_timeout_s
        )
        self.metrics = metrics

    def create_charge(
        self,
        *,
        merchant_reference: str,
        amount_minor: int,
        currency: str,
        request_fingerprint: str,
        idempotency_key: str | None = None,
        fault_mode: str | None = None,
        purpose: CallPurpose = "normal_submission",
    ) -> ProviderChargeResult:
        headers: dict[str, str] = {}
        if idempotency_key:
            headers["Idempotency-Key"] = idempotency_key
        payload: dict[str, Any] = {
            "merchant_reference": merchant_reference,
            "amount_minor": amount_minor,
            "currency": currency,
            "request_fingerprint": request_fingerprint,
        }
        if fault_mode:
            payload["fault_mode"] = fault_mode
        try:
            with httpx.Client(base_url=self.base_url, timeout=self.timeout_s) as client:
                response = client.post("/provider/charges", json=payload, headers=headers)
        except httpx.TimeoutException:
            result = ProviderChargeResult(
                ok=False,
                timed_out=True,
                status_code=None,
                charge_id=None,
                body=None,
                error="timeout",
            )
            self._record_charge(purpose, result)
            return result
        except httpx.HTTPError as exc:
            result = ProviderChargeResult(
                ok=False,
                timed_out=False,
                status_code=None,
                charge_id=None,
                body=None,
                error=type(exc).__name__,
            )
            self._record_charge(purpose, result)
            return result
        if response.status_code >= 400:
            result = ProviderChargeResult(
                ok=False,
                timed_out=False,
                status_code=response.status_code,
                charge_id=None,
                body=_safe_json(response),
                error=f"http_{response.status_code}",
            )
            self._record_charge(purpose, result)
            return result
        body = response.json()
        result = ProviderChargeResult(
            ok=True,
            timed_out=False,
            status_code=response.status_code,
            charge_id=UUID(str(body["id"])),
            body=body,
            idempotent_replay=bool(body.get("idempotent_replay")),
        )
        self._record_charge(purpose, result)
        return result

    def lookup_by_reference(
        self,
        merchant_reference: str,
        *,
        include_hidden: bool = False,
        purpose: CallPurpose = "scheduled_reconciliation",
    ) -> ProviderLookupResult:
        params = {"include_hidden": "true"} if include_hidden else None
        try:
            with httpx.Client(base_url=self.base_url, timeout=self.timeout_s) as client:
                response = client.get(
                    f"/provider/charges/by-reference/{merchant_reference}",
                    params=params,
                )
        except httpx.TimeoutException:
            result = ProviderLookupResult(
                ok=False, status_code=None, charges=[], error="timeout"
            )
            self._record_lookup(purpose, result, include_hidden=include_hidden)
            return result
        except httpx.HTTPError as exc:
            result = ProviderLookupResult(
                ok=False, status_code=None, charges=[], error=type(exc).__name__
            )
            self._record_lookup(purpose, result, include_hidden=include_hidden)
            return result
        if response.status_code >= 400:
            result = ProviderLookupResult(
                ok=False,
                status_code=response.status_code,
                charges=[],
                error=f"http_{response.status_code}",
            )
            self._record_lookup(purpose, result, include_hidden=include_hidden)
            return result
        body = response.json()
        charges = list(body.get("charges") or [])
        result = ProviderLookupResult(
            ok=True, status_code=response.status_code, charges=charges, error=None
        )
        self._record_lookup(purpose, result, include_hidden=include_hidden)
        return result

    def _record_charge(self, purpose: CallPurpose, result: ProviderChargeResult) -> None:
        if self.metrics is None:
            return
        self.metrics.record(
            kind="charge",
            purpose=purpose,
            timed_out=result.timed_out,
            ok=result.ok,
        )

    def _record_lookup(
        self,
        purpose: CallPurpose,
        result: ProviderLookupResult,
        *,
        include_hidden: bool,
    ) -> None:
        if self.metrics is None:
            return
        self.metrics.record(
            kind="lookup",
            purpose=purpose,
            timed_out=result.error == "timeout",
            ok=result.ok,
            laboratory_include_hidden=include_hidden,
        )


def _safe_json(response: httpx.Response) -> dict[str, Any] | None:
    try:
        data = response.json()
    except ValueError:
        return None
    return data if isinstance(data, dict) else None
