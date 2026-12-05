"""Experiment 007 consumer pipeline: breaker → downstream → durable retry."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.outbox.events import parse_payment_succeeded_event, validation_failure_kind
from app.outbox.faults import maybe_lab_crash, record_checkpoint
from consumer.breaker import BreakerConfig, CircuitBreaker
from consumer.bulkhead import bulkheads
from consumer.coordination import release_probe_lease, try_acquire_probe_lease
from consumer.downstream_client import call_create_operation, lookup_operation
from consumer.models import CurrencyTotal, FinancialProjection, ProcessedEvent
from consumer.retry_models import AggregateGapBlock, RetryState, RetryWork
from consumer.retry_service import mark_completed, mark_parked, mark_unknown, upsert_schedule
from consumer.settings import ConsumerSettings

_breakers: dict[str, CircuitBreaker] = {}
_global_retry_spent = 0


@dataclass
class PipelineResult:
    outcome: str
    event_id: UUID | None
    detail: str | None = None
    http_attempt: bool = False


def get_breaker(owner: str) -> CircuitBreaker:
    settings = ConsumerSettings()
    if owner not in _breakers:
        _breakers[owner] = CircuitBreaker(
            name=f"downstream:{owner}",
            config=BreakerConfig(
                failure_threshold=settings.breaker_failure_threshold,
                minimum_requests=settings.breaker_minimum_requests,
                window_seconds=settings.breaker_window_seconds,
                open_seconds=settings.breaker_open_seconds,
                half_open_max_probes=settings.breaker_half_open_max_probes,
            ),
        )
    return _breakers[owner]


def reset_pipeline_state() -> None:
    global _global_retry_spent
    _breakers.clear()
    _global_retry_spent = 0


def _apply_local_projection(session: Session, event: Any, owner: str) -> None:
    if session.get(ProcessedEvent, event.event_id) is not None:
        return
    session.add(
        ProcessedEvent(
            event_id=event.event_id,
            event_type=event.event_type,
            aggregate_id=event.aggregate_id,
            aggregate_version=event.aggregate_version,
            consumer_owner=owner,
        )
    )
    found = session.scalar(
        select(FinancialProjection).where(
            FinancialProjection.source_event_id == event.event_id
        )
    )
    if found is None:
        session.add(
            FinancialProjection(
                payment_id=event.payload.payment_id,
                amount_minor=event.payload.amount_minor,
                currency=event.payload.currency,
                source_event_id=event.event_id,
            )
        )
        total = session.get(CurrencyTotal, event.payload.currency)
        if total is None:
            session.add(
                CurrencyTotal(
                    currency=event.payload.currency,
                    total_amount_minor=event.payload.amount_minor,
                    update_count=1,
                )
            )
        else:
            total.total_amount_minor += event.payload.amount_minor
            total.update_count += 1


def _schedule(
    session: Session,
    event: Any,
    *,
    failure_class: str,
    error: str,
    strategy: str,
    immediate: bool = False,
    consume_budget: bool = True,
) -> RetryWork:
    return upsert_schedule(
        session,
        operation_id=event.event_id,
        event_id=event.event_id,
        aggregate_id=event.aggregate_id,
        aggregate_version=event.aggregate_version,
        payment_id=event.payload.payment_id,
        amount_minor=event.payload.amount_minor,
        currency=event.payload.currency,
        failure_class=failure_class,
        error=error,
        strategy=strategy,
        immediate=immediate,
        consume_budget=consume_budget,
    )


def process_payment_succeeded(
    session: Session,
    raw: Any,
    *,
    owner: str,
    traffic_class: str = "fresh",
) -> PipelineResult:
    global _global_retry_spent
    settings = ConsumerSettings()
    kind = validation_failure_kind(raw)
    if kind != "ok":
        return PipelineResult(outcome="rejected", event_id=None, detail=kind)

    assert isinstance(raw, dict)
    event = parse_payment_succeeded_event(raw)

    if settings.enforce_aggregate_order and event.aggregate_version >= 3:
        if session.get(ProcessedEvent, event.event_id) is None:
            session.merge(
                AggregateGapBlock(
                    aggregate_id=event.aggregate_id,
                    blocked_version=event.aggregate_version,
                    expected_version=event.aggregate_version - 1,
                    event_id=event.event_id,
                    status="blocked",
                )
            )
            session.commit()
            return PipelineResult(
                outcome="parked_gap",
                event_id=event.event_id,
                detail="missing_predecessor",
            )

    if session.get(ProcessedEvent, event.event_id) is not None:
        return PipelineResult(outcome="duplicate", event_id=event.event_id)

    if not bulkheads.try_acquire(traffic_class):
        _schedule(
            session,
            event,
            failure_class="admission_rejected",
            error="bulkhead_full",
            strategy=settings.recovery_strategy,
            consume_budget=False,
        )
        session.commit()
        return PipelineResult(outcome="scheduled", event_id=event.event_id, detail="bulkhead_full")

    breaker = get_breaker(owner)
    use_breaker = settings.recovery_strategy in {"breaker", "breaker_budget", "controlled"}
    probe_held = False
    try:
        if use_breaker:
            allowed, reason = breaker.allow()
            if not allowed:
                _schedule(
                    session,
                    event,
                    failure_class="breaker_open",
                    error=reason,
                    strategy=settings.recovery_strategy,
                    consume_budget=False,
                )
                session.commit()
                return PipelineResult(
                    outcome="breaker_rejected",
                    event_id=event.event_id,
                    detail=reason,
                )
            if reason == "half_open_probe" and settings.coordinated_probes:
                if not try_acquire_probe_lease(session, dependency="downstream", owner=owner):
                    breaker.record(success=False, kind="http_503")
                    _schedule(
                        session,
                        event,
                        failure_class="probe_admission_denied",
                        error="coordinated_probe_denied",
                        strategy=settings.recovery_strategy,
                        consume_budget=False,
                    )
                    session.commit()
                    return PipelineResult(
                        outcome="breaker_rejected",
                        event_id=event.event_id,
                        detail="coordinated_probe_denied",
                    )
                probe_held = True

        if traffic_class == "retry" and _global_retry_spent >= settings.global_retry_budget:
            _schedule(
                session,
                event,
                failure_class="global_budget",
                error="global_retry_budget_exhausted",
                strategy=settings.recovery_strategy,
                consume_budget=False,
            )
            session.commit()
            return PipelineResult(
                outcome="budget_exhausted",
                event_id=event.event_id,
                detail="global_retry_budget",
            )

        result = call_create_operation(
            operation_id=event.event_id,
            payment_id=event.payload.payment_id,
            source_event_id=event.event_id,
            amount_minor=event.payload.amount_minor,
            currency=event.payload.currency,
        )
        if traffic_class == "retry":
            _global_retry_spent += 1

        if result.ok:
            if use_breaker:
                breaker.record(success=True, kind="http")
            _apply_local_projection(session, event, owner)
            mark_completed(session, event.event_id)
            session.commit()
            record_checkpoint(
                "CONSUMER_AFTER_EFFECT_BEFORE_ACK",
                event_id=str(event.event_id),
                run_id=settings.experiment_007_run_id or None,
            )
            maybe_lab_crash("CONSUMER_AFTER_EFFECT_BEFORE_ACK", event_id=str(event.event_id))
            return PipelineResult(outcome="completed", event_id=event.event_id, http_attempt=True)

        if result.kind == "permanent":
            _schedule(
                session,
                event,
                failure_class="permanent",
                error=result.error or "permanent",
                strategy=settings.recovery_strategy,
            )
            mark_parked(session, event.event_id, result.error or "permanent")
            session.commit()
            # Durable park intent first; optional reject→DLX for physical DLQ labs.
            if settings.consumer_dlq_after_park:
                return PipelineResult(
                    outcome="parked_dlq",
                    event_id=event.event_id,
                    detail="permanent_dlq",
                    http_attempt=True,
                )
            return PipelineResult(
                outcome="parked", event_id=event.event_id, detail="permanent", http_attempt=True
            )

        if result.ambiguous or result.kind == "timeout":
            lookup = lookup_operation(event.event_id)
            if lookup.ok:
                if use_breaker:
                    breaker.record(success=True, kind="http")
                _apply_local_projection(session, event, owner)
                mark_completed(session, event.event_id)
                session.commit()
                return PipelineResult(
                    outcome="completed",
                    event_id=event.event_id,
                    detail="reconciled_after_timeout",
                    http_attempt=True,
                )
            if use_breaker:
                breaker.record(success=False, kind="timeout")
            work = _schedule(
                session,
                event,
                failure_class="unknown",
                error=result.error or "timeout",
                strategy=settings.recovery_strategy,
                immediate=settings.recovery_strategy == "immediate_retry",
            )
            mark_unknown(session, event.event_id, result.error or "timeout")
            row = session.scalar(select(RetryWork).where(RetryWork.operation_id == event.event_id))
            if row is not None:
                row.state = RetryState.UNKNOWN.value
            session.commit()
            return PipelineResult(
                outcome="unknown",
                event_id=event.event_id,
                detail=result.kind,
                http_attempt=True,
            )

        if use_breaker:
            breaker.record(
                success=False,
                kind="http_503" if result.kind == "http_503" else "network",
            )
        work = _schedule(
            session,
            event,
            failure_class=result.kind,
            error=result.error or result.kind,
            strategy=settings.recovery_strategy,
            immediate=settings.recovery_strategy == "immediate_retry",
        )
        session.commit()
        record_checkpoint(
            "CONSUMER_AFTER_RETRY_SCHEDULE_COMMIT",
            event_id=str(event.event_id),
            run_id=settings.experiment_007_run_id or None,
        )
        maybe_lab_crash(
            "CONSUMER_AFTER_RETRY_SCHEDULE_COMMIT",
            event_id=str(event.event_id),
        )
        outcome = "exhausted" if work.state == RetryState.EXHAUSTED.value else "scheduled"
        return PipelineResult(
            outcome=outcome, event_id=event.event_id, detail=result.kind, http_attempt=True
        )
    finally:
        bulkheads.release(traffic_class)
        if probe_held:
            release_probe_lease(session, dependency="downstream", owner=owner)
            session.commit()
