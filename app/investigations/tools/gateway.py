"""Approved tool gateway — allowlist, schema validation, scope, and audit."""

from __future__ import annotations

import hashlib
import json
import re
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid4

from pydantic import ValidationError
from sqlalchemy.orm import Session

from app.config import Settings
from app.investigations.contracts import ALLOWED_TOOL_NAMES, SENSITIVE_ACTION_NAMES, ToolErrorClass
from app.investigations.models import AiEvidence, AiToolCall
from app.investigations.tools.handlers import HandlerResult, ToolFaultInjection, ToolHandlers
from app.investigations.tools.schemas import TOOL_ARGUMENT_MODELS

_UUID_RE = re.compile(
    r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$"
)


@dataclass
class ToolResponse:
    tool_call_id: str
    tool_name: str
    source_system: str
    retrieved_at: str
    business_ids: dict[str, str]
    result: dict[str, Any] | None
    error_class: str | None
    freshness: str | None = None
    authorized: bool = True
    rejected_reason: str | None = None

    def to_audit_dict(self) -> dict[str, Any]:
        return {
            "tool_call_id": self.tool_call_id,
            "tool_name": self.tool_name,
            "source_system": self.source_system,
            "retrieved_at": self.retrieved_at,
            "business_ids": self.business_ids,
            "result": self.result,
            "error_class": self.error_class,
            "freshness": self.freshness,
            "authorized": self.authorized,
            "rejected_reason": self.rejected_reason,
        }


@dataclass
class GatewayBudget:
    max_tool_calls: int = 20
    tool_timeout_s: float = 5.0
    calls_made: int = 0


@dataclass
class ToolGateway:
    """Deterministic execution boundary between agents and domain data."""

    session: Session
    investigation_id: UUID
    authorized_payment_ids: set[UUID]
    settings: Settings = field(default_factory=Settings)
    faults: ToolFaultInjection = field(default_factory=ToolFaultInjection)
    budget: GatewayBudget = field(default_factory=GatewayBudget)
    persist: bool = True
    _handlers: ToolHandlers | None = field(default=None, init=False, repr=False)

    def __post_init__(self) -> None:
        self._handlers = ToolHandlers(self.session, settings=self.settings, faults=self.faults)

    @property
    def handlers(self) -> ToolHandlers:
        assert self._handlers is not None
        return self._handlers

    def call(self, tool_name: str, arguments: dict[str, Any]) -> ToolResponse:
        call_id = uuid4()
        retrieved_at = datetime.now(UTC).isoformat()
        start = time.perf_counter()

        if tool_name in SENSITIVE_ACTION_NAMES or tool_name not in ALLOWED_TOOL_NAMES:
            resp = ToolResponse(
                tool_call_id=str(call_id),
                tool_name=tool_name,
                source_system="gateway",
                retrieved_at=retrieved_at,
                business_ids={},
                result=None,
                error_class=ToolErrorClass.UNAUTHORIZED.value,
                authorized=False,
                rejected_reason=f"tool {tool_name!r} is not on the approved allowlist",
            )
            self._persist(call_id, tool_name, arguments, resp, start)
            return resp

        if self.budget.calls_made >= self.budget.max_tool_calls:
            resp = ToolResponse(
                tool_call_id=str(call_id),
                tool_name=tool_name,
                source_system="gateway",
                retrieved_at=retrieved_at,
                business_ids={},
                result=None,
                error_class=ToolErrorClass.UNAUTHORIZED.value,
                authorized=False,
                rejected_reason="maximum tool-call budget exhausted",
            )
            self._persist(call_id, tool_name, arguments, resp, start)
            return resp

        model_cls = TOOL_ARGUMENT_MODELS[tool_name]
        try:
            parsed = model_cls.model_validate(arguments)
        except ValidationError as exc:
            resp = ToolResponse(
                tool_call_id=str(call_id),
                tool_name=tool_name,
                source_system="gateway",
                retrieved_at=retrieved_at,
                business_ids={},
                result=None,
                error_class=ToolErrorClass.MALFORMED.value,
                authorized=False,
                rejected_reason=str(exc),
            )
            self._persist(call_id, tool_name, arguments, resp, start)
            return resp

        # Scope check for payment-scoped tools.
        payment_id = getattr(parsed, "payment_id", None)
        if isinstance(payment_id, UUID) and payment_id not in self.authorized_payment_ids:
            resp = ToolResponse(
                tool_call_id=str(call_id),
                tool_name=tool_name,
                source_system="gateway",
                retrieved_at=retrieved_at,
                business_ids={"payment_id": str(payment_id)},
                result=None,
                error_class=ToolErrorClass.UNAUTHORIZED.value,
                authorized=False,
                rejected_reason="cross-tenant or out-of-scope payment_id rejected",
            )
            self._persist(call_id, tool_name, arguments, resp, start)
            return resp

        handler_result = self._dispatch(tool_name, parsed)
        self.budget.calls_made += 1
        resp = ToolResponse(
            tool_call_id=str(call_id),
            tool_name=tool_name,
            source_system=handler_result.source_system,
            retrieved_at=retrieved_at,
            business_ids=handler_result.business_ids,
            result=_sanitize(handler_result.data),
            error_class=(
                handler_result.error_class.value if handler_result.error_class else None
            ),
            freshness=handler_result.freshness,
            authorized=True,
        )
        self._persist(call_id, tool_name, arguments, resp, start, handler_result)
        return resp

    def _dispatch(self, tool_name: str, parsed: Any) -> HandlerResult:
        h = self.handlers
        if tool_name == "get_payment":
            return h.get_payment(parsed.payment_id)
        if tool_name == "get_payment_events":
            return h.get_payment_events(parsed.payment_id)
        if tool_name == "get_provider_submission_attempts":
            return h.get_provider_submission_attempts(parsed.payment_id)
        if tool_name == "get_provider_operation_status":
            return h.get_provider_operation_status(parsed.operation_id)
        if tool_name == "get_reconciliation_status":
            return h.get_reconciliation_status(parsed.payment_id)
        if tool_name == "get_external_discrepancies":
            return h.get_external_discrepancies(parsed.payment_id)
        if tool_name == "get_downstream_effects":
            return h.get_downstream_effects(parsed.payment_id)
        if tool_name == "get_retry_history":
            return h.get_retry_history(parsed.operation_id)
        if tool_name == "get_outbox_events":
            return h.get_outbox_events(parsed.payment_id)
        if tool_name == "get_business_policy":
            return h.get_business_policy(parsed.payment_id)
        return HandlerResult(
            source_system="gateway",
            error_class=ToolErrorClass.UNAUTHORIZED,
            error_detail="unreachable",
        )

    def _persist(
        self,
        call_id: UUID,
        tool_name: str,
        arguments: dict[str, Any],
        resp: ToolResponse,
        start: float,
        handler_result: HandlerResult | None = None,
    ) -> None:
        if not self.persist:
            return
        latency_ms = int((time.perf_counter() - start) * 1000)
        row = AiToolCall(
            id=call_id,
            investigation_id=self.investigation_id,
            tool_name=tool_name,
            source_system=resp.source_system,
            arguments_json=_sanitize(arguments) or {},
            result_json=resp.result,
            error_class=resp.error_class,
            authorized=resp.authorized,
            rejected_reason=resp.rejected_reason,
            latency_ms=latency_ms,
        )
        self.session.add(row)
        if resp.authorized and resp.result is not None and handler_result is not None:
            content = resp.result
            digest = hashlib.sha256(
                json.dumps(content, sort_keys=True, default=str).encode()
            ).hexdigest()
            self.session.add(
                AiEvidence(
                    investigation_id=self.investigation_id,
                    tool_call_id=call_id,
                    evidence_key=f"{tool_name}:{call_id}",
                    source_system=resp.source_system,
                    content_json=content,
                    content_hash=digest,
                    freshness=resp.freshness,
                )
            )
        self.session.flush()


def _sanitize(value: Any) -> Any:
    """Redact secret-like keys from nested structures."""
    if value is None:
        return None
    if isinstance(value, dict):
        out: dict[str, Any] = {}
        for k, v in value.items():
            key_l = str(k).lower()
            if any(s in key_l for s in ("api_key", "secret", "password", "token", "authorization")):
                out[str(k)] = "[REDACTED]"
            else:
                out[str(k)] = _sanitize(v)
        return out
    if isinstance(value, list):
        return [_sanitize(v) for v in value]
    return value


def is_uuid_string(value: str) -> bool:
    return bool(_UUID_RE.match(value))
