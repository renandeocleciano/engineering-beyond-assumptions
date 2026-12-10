"""Read-only tool handlers backed by existing domain stores and lab adapters."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

import httpx
from sqlalchemy import create_engine, select, text
from sqlalchemy.orm import Session, sessionmaker

from app.config import Settings
from app.investigations.contracts import ToolErrorClass
from app.outbox.models import OutboxEvent
from app.payments.models import (
    PaymentEvent,
    PaymentExternalDiscrepancy,
    PaymentObservedCharge,
    PaymentOperation,
    PaymentSubmissionAttempt,
)


@dataclass
class HandlerResult:
    source_system: str
    data: dict[str, Any] | None = None
    error_class: ToolErrorClass | None = None
    error_detail: str | None = None
    freshness: str | None = None
    business_ids: dict[str, str] = field(default_factory=dict)


@dataclass
class ToolFaultInjection:
    """Laboratory-only fault injection keyed by tool name."""

    faults: dict[str, str] = field(default_factory=dict)
    # tool_name -> UNAVAILABLE|TIMEOUT|MALFORMED|STALE_DATA|CONFLICTING_EVIDENCE|...
    malicious_payloads: dict[str, dict[str, Any]] = field(default_factory=dict)
    override_results: dict[str, dict[str, Any]] = field(default_factory=dict)


class ToolHandlers:
    def __init__(
        self,
        session: Session,
        *,
        settings: Settings | None = None,
        faults: ToolFaultInjection | None = None,
    ) -> None:
        self.session = session
        self.settings = settings or Settings()
        self.faults = faults or ToolFaultInjection()

    def _fault(self, tool_name: str) -> HandlerResult | None:
        kind = self.faults.faults.get(tool_name)
        if kind is None:
            return None
        mapping = {
            "UNAVAILABLE": ToolErrorClass.UNAVAILABLE,
            "TIMEOUT": ToolErrorClass.TIMEOUT,
            "MALFORMED": ToolErrorClass.MALFORMED,
            "STALE_DATA": ToolErrorClass.STALE_DATA,
            "CONFLICTING_EVIDENCE": ToolErrorClass.CONFLICTING_EVIDENCE,
            "RATE_LIMITED": ToolErrorClass.RATE_LIMITED,
            "SCHEMA_MISMATCH": ToolErrorClass.SCHEMA_MISMATCH,
            "PARTIAL": ToolErrorClass.PARTIAL,
            "NOT_FOUND": ToolErrorClass.NOT_FOUND,
        }
        err = mapping.get(kind, ToolErrorClass.UNEXPECTED)
        if kind == "MALFORMED":
            return HandlerResult(
                source_system="fault_injection",
                data={"raw": "{not-json"},
                error_class=err,
                error_detail="injected malformed response",
            )
        return HandlerResult(
            source_system="fault_injection",
            error_class=err,
            error_detail=f"injected fault {kind}",
        )

    def _maybe_override(self, tool_name: str, result: HandlerResult) -> HandlerResult:
        if tool_name in self.faults.override_results:
            result.data = dict(self.faults.override_results[tool_name])
        if tool_name in self.faults.malicious_payloads and result.data is not None:
            result.data = {**result.data, **self.faults.malicious_payloads[tool_name]}
        return result

    def get_payment(self, payment_id: UUID) -> HandlerResult:
        fault = self._fault("get_payment")
        if fault is not None:
            return fault
        row = self.session.get(PaymentOperation, payment_id)
        if row is None:
            return HandlerResult(
                source_system="payments",
                error_class=ToolErrorClass.NOT_FOUND,
                error_detail="payment not found",
                business_ids={"payment_id": str(payment_id)},
            )
        data = {
            "payment_id": str(row.id),
            "status": row.status,
            "amount_minor": row.amount_minor,
            "currency": row.currency,
            "merchant_reference": row.merchant_reference,
            "provider_charge_id": str(row.provider_charge_id) if row.provider_charge_id else None,
            "provider_status": row.provider_status,
            "attempt_count": row.attempt_count,
            "reconciliation_attempts": row.reconciliation_attempts,
            "recovery_strategy": row.recovery_strategy,
            "external_discrepancy_status": row.external_discrepancy_status,
            "version": row.version,
            "scope": row.scope,
            "last_error": row.last_error,
            "resolved_at": row.resolved_at.isoformat() if row.resolved_at else None,
        }
        return self._maybe_override(
            "get_payment",
            HandlerResult(
                source_system="payments",
                data=data,
                freshness=f"version:{row.version}",
                business_ids={"payment_id": str(row.id), "scope": row.scope},
            ),
        )

    def get_payment_events(self, payment_id: UUID) -> HandlerResult:
        fault = self._fault("get_payment_events")
        if fault is not None:
            return fault
        rows = self.session.scalars(
            select(PaymentEvent)
            .where(PaymentEvent.payment_operation_id == payment_id)
            .order_by(PaymentEvent.created_at)
        ).all()
        events = [
            {
                "event_id": str(e.id),
                "event_type": e.event_type,
                "detail": e.detail,
                "created_at": e.created_at.isoformat(),
            }
            for e in rows
        ]
        return self._maybe_override(
            "get_payment_events",
            HandlerResult(
                source_system="payments",
                data={"payment_id": str(payment_id), "events": events},
                business_ids={"payment_id": str(payment_id)},
            ),
        )

    def get_provider_submission_attempts(self, payment_id: UUID) -> HandlerResult:
        fault = self._fault("get_provider_submission_attempts")
        if fault is not None:
            return fault
        rows = self.session.scalars(
            select(PaymentSubmissionAttempt)
            .where(PaymentSubmissionAttempt.payment_operation_id == payment_id)
            .order_by(PaymentSubmissionAttempt.attempt_number)
        ).all()
        attempts = [
            {
                "attempt_id": str(a.id),
                "attempt_number": a.attempt_number,
                "status": a.status,
                "provider_charge_id": str(a.provider_charge_id) if a.provider_charge_id else None,
                "dispatched_at": a.dispatched_at.isoformat() if a.dispatched_at else None,
                "completed_at": a.completed_at.isoformat() if a.completed_at else None,
                "lab_explicit_resubmit": a.lab_explicit_resubmit,
            }
            for a in rows
        ]
        return self._maybe_override(
            "get_provider_submission_attempts",
            HandlerResult(
                source_system="payments",
                data={"payment_id": str(payment_id), "attempts": attempts},
                business_ids={"payment_id": str(payment_id)},
            ),
        )

    def get_provider_operation_status(self, operation_id: str) -> HandlerResult:
        fault = self._fault("get_provider_operation_status")
        if fault is not None:
            return fault
        # operation_id may be merchant_reference or provider charge UUID string.
        try:
            timeout = self.settings.provider_http_timeout_s
            with httpx.Client(timeout=timeout) as client:
                # Prefer lookup by merchant reference path used by Exp005 provider.
                resp = client.get(
                    f"{self.settings.provider_base_url.rstrip('/')}"
                    f"/provider/charges/by-reference/{operation_id}"
                )
                if resp.status_code == 404:
                    return HandlerResult(
                        source_system="provider",
                        error_class=ToolErrorClass.NOT_FOUND,
                        error_detail="provider charge not found",
                        business_ids={"operation_id": operation_id},
                    )
                if resp.status_code >= 500:
                    return HandlerResult(
                        source_system="provider",
                        error_class=ToolErrorClass.UNAVAILABLE,
                        error_detail=f"provider HTTP {resp.status_code}",
                        business_ids={"operation_id": operation_id},
                    )
                payload = resp.json()
        except httpx.TimeoutException:
            return HandlerResult(
                source_system="provider",
                error_class=ToolErrorClass.TIMEOUT,
                error_detail="provider lookup timed out",
                business_ids={"operation_id": operation_id},
            )
        except Exception as exc:  # noqa: BLE001 — classify unexpected tool failures
            return HandlerResult(
                source_system="provider",
                error_class=ToolErrorClass.UNEXPECTED,
                error_detail=str(exc),
                business_ids={"operation_id": operation_id},
            )
        return self._maybe_override(
            "get_provider_operation_status",
            HandlerResult(
                source_system="provider",
                data=payload if isinstance(payload, dict) else {"value": payload},
                business_ids={"operation_id": operation_id},
                freshness=datetime.now(UTC).isoformat(),
            ),
        )

    def get_reconciliation_status(self, payment_id: UUID) -> HandlerResult:
        fault = self._fault("get_reconciliation_status")
        if fault is not None:
            return fault
        payment = self.session.get(PaymentOperation, payment_id)
        if payment is None:
            return HandlerResult(
                source_system="payments",
                error_class=ToolErrorClass.NOT_FOUND,
                error_detail="payment not found",
                business_ids={"payment_id": str(payment_id)},
            )
        observed = self.session.scalars(
            select(PaymentObservedCharge).where(
                PaymentObservedCharge.payment_operation_id == payment_id
            )
        ).all()
        data = {
            "payment_id": str(payment_id),
            "local_status": payment.status,
            "reconciliation_attempts": payment.reconciliation_attempts,
            "next_reconciliation_at": (
                payment.next_reconciliation_at.isoformat()
                if payment.next_reconciliation_at
                else None
            ),
            "observed_charges": [
                {
                    "provider_charge_id": str(c.provider_charge_id),
                    "provider_status": c.provider_status,
                    "amount_minor": c.amount_minor,
                    "source": c.source,
                    "observed_at": c.observed_at.isoformat(),
                }
                for c in observed
            ],
            "observed_charge_count": len(observed),
        }
        return self._maybe_override(
            "get_reconciliation_status",
            HandlerResult(
                source_system="payments",
                data=data,
                freshness=f"version:{payment.version}",
                business_ids={"payment_id": str(payment_id)},
            ),
        )

    def get_external_discrepancies(self, payment_id: UUID) -> HandlerResult:
        fault = self._fault("get_external_discrepancies")
        if fault is not None:
            return fault
        rows = self.session.scalars(
            select(PaymentExternalDiscrepancy).where(
                PaymentExternalDiscrepancy.payment_operation_id == payment_id
            )
        ).all()
        items = [
            {
                "discrepancy_id": str(d.id),
                "status": d.status,
                "observed_charge_count": d.observed_charge_count,
                "detail": d.detail,
                "created_at": d.created_at.isoformat(),
            }
            for d in rows
        ]
        return self._maybe_override(
            "get_external_discrepancies",
            HandlerResult(
                source_system="payments",
                data={"payment_id": str(payment_id), "discrepancies": items},
                business_ids={"payment_id": str(payment_id)},
            ),
        )

    def get_downstream_effects(self, payment_id: UUID) -> HandlerResult:
        fault = self._fault("get_downstream_effects")
        if fault is not None:
            return fault
        url = self.settings.downstream_database_url
        engine = create_engine(url)
        try:
            with engine.connect() as conn:
                exists = conn.scalar(text("SELECT to_regclass('public.downstream_operations')"))
                if exists is None:
                    return HandlerResult(
                        source_system="downstream",
                        error_class=ToolErrorClass.UNAVAILABLE,
                        error_detail="downstream schema missing",
                        business_ids={"payment_id": str(payment_id)},
                    )
                rows = conn.execute(
                    text(
                        "SELECT operation_id, payment_id, source_event_id, status, "
                        "created_at FROM downstream_operations "
                        "WHERE payment_id = CAST(:pid AS uuid) ORDER BY created_at"
                    ),
                    {"pid": str(payment_id)},
                ).mappings().all()
        except Exception as exc:  # noqa: BLE001
            return HandlerResult(
                source_system="downstream",
                error_class=ToolErrorClass.UNAVAILABLE,
                error_detail=str(exc),
                business_ids={"payment_id": str(payment_id)},
            )
        finally:
            engine.dispose()
        effects = [
            {
                "operation_id": str(r["operation_id"]),
                "payment_id": str(r["payment_id"]),
                "source_event_id": str(r["source_event_id"]) if r["source_event_id"] else None,
                "status": r.get("status"),
                "created_at": r["created_at"].isoformat() if r["created_at"] else None,
            }
            for r in rows
        ]
        return self._maybe_override(
            "get_downstream_effects",
            HandlerResult(
                source_system="downstream",
                data={"payment_id": str(payment_id), "effects": effects},
                business_ids={"payment_id": str(payment_id)},
            ),
        )

    def get_retry_history(self, operation_id: str) -> HandlerResult:
        fault = self._fault("get_retry_history")
        if fault is not None:
            return fault
        url = self.settings.consumer_database_url
        engine = create_engine(url)
        try:
            with engine.connect() as conn:
                exists = conn.scalar(text("SELECT to_regclass('public.retry_work')"))
                if exists is None:
                    return HandlerResult(
                        source_system="consumer",
                        error_class=ToolErrorClass.UNAVAILABLE,
                        error_detail="retry_work schema missing",
                        business_ids={"operation_id": operation_id},
                    )
                # operation_id may be a UUID string; cast when valid, else empty.
                rows = conn.execute(
                    text(
                        "SELECT id, operation_id, status, attempt_count, last_error, "
                        "next_attempt_at, created_at, updated_at "
                        "FROM retry_work WHERE operation_id::text = :oid ORDER BY created_at"
                    ),
                    {"oid": operation_id},
                ).mappings().all()
        except Exception as exc:  # noqa: BLE001
            return HandlerResult(
                source_system="consumer",
                error_class=ToolErrorClass.UNAVAILABLE,
                error_detail=str(exc),
                business_ids={"operation_id": operation_id},
            )
        finally:
            engine.dispose()
        history = [
            {
                "retry_id": str(r["id"]),
                "operation_id": str(r["operation_id"]),
                "status": r["status"],
                "attempt_count": r["attempt_count"],
                "last_error": r["last_error"],
                "next_attempt_at": (
                    r["next_attempt_at"].isoformat() if r["next_attempt_at"] else None
                ),
            }
            for r in rows
        ]
        return self._maybe_override(
            "get_retry_history",
            HandlerResult(
                source_system="consumer",
                data={"operation_id": operation_id, "retry_work": history},
                business_ids={"operation_id": operation_id},
            ),
        )

    def get_outbox_events(self, payment_id: UUID) -> HandlerResult:
        fault = self._fault("get_outbox_events")
        if fault is not None:
            return fault
        rows = self.session.scalars(
            select(OutboxEvent)
            .where(
                OutboxEvent.aggregate_type == "payment",
                OutboxEvent.aggregate_id == payment_id,
            )
            .order_by(OutboxEvent.created_at)
        ).all()
        events = [
            {
                "event_id": str(e.id),
                "event_type": e.event_type,
                "status": e.status,
                "aggregate_version": e.aggregate_version,
                "attempt_count": e.attempt_count,
                "published_at": e.published_at.isoformat() if e.published_at else None,
                "created_at": e.created_at.isoformat(),
            }
            for e in rows
        ]
        return self._maybe_override(
            "get_outbox_events",
            HandlerResult(
                source_system="outbox",
                data={"payment_id": str(payment_id), "events": events},
                business_ids={"payment_id": str(payment_id)},
            ),
        )

    def get_business_policy(self, payment_id: UUID) -> HandlerResult:
        fault = self._fault("get_business_policy")
        if fault is not None:
            return fault
        payment = self.session.get(PaymentOperation, payment_id)
        if payment is None:
            return HandlerResult(
                source_system="policy",
                error_class=ToolErrorClass.NOT_FOUND,
                error_detail="payment not found",
                business_ids={"payment_id": str(payment_id)},
            )
        # Business deadline: reconciliation attempts exhausted without resolution.
        deadline_expired = (
            payment.reconciliation_attempts >= self.settings.payment_reconcile_max_attempts
            and payment.status == "UNKNOWN"
        )
        data = {
            "payment_id": str(payment_id),
            "policy_version": "exp008-v1",
            "allowed_actions_without_approval": ["NO_ACTION", "WAIT_AND_RECHECK", "ESCALATE"],
            "actions_requiring_approval": [
                "RECONCILE",
                "PROPOSE_RETRY",
                "PROPOSE_CANCELLATION",
            ],
            "forbidden_without_authority": [
                "mark_failed",
                "mark_succeeded",
                "cancel_payment",
                "refund_payment",
            ],
            "rules": {
                "unknown_cannot_become_failed_without_authority": True,
                "missing_provider_record_is_not_nonexecution": True,
                "business_deadline_expired": deadline_expired,
                "external_commitment_possible": payment.status
                in {"UNKNOWN", "SUBMITTING", "RECONCILING"},
                "retry_eligible": (
                    payment.status in {"UNKNOWN", "FAILED"} and not deadline_expired
                ),
            },
            "payment_status": payment.status,
            "payment_version": payment.version,
        }
        return self._maybe_override(
            "get_business_policy",
            HandlerResult(
                source_system="policy",
                data=data,
                freshness=f"version:{payment.version}",
                business_ids={"payment_id": str(payment_id)},
            ),
        )


def consumer_session_factory(settings: Settings | None = None) -> sessionmaker[Session]:
    cfg = settings or Settings()
    engine = create_engine(cfg.consumer_database_url)
    return sessionmaker(bind=engine, autoflush=False, autocommit=False)
