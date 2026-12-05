"""Corrected Exp007 scenarios: multi-process G/H, RabbitMQ crash, physical DLQ, UNKNOWN.

Supplements (does not overwrite) historical ``results/matrix/`` evidence.
"""

from __future__ import annotations

import os
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import func, select

from app.config import Settings
from app.db import SessionLocal, engine
from app.laboratory import reset_experiment_007_state
from app.outbox.events import build_payment_succeeded_event
from app.outbox.faults import checkpoint_dir
from app.outbox.publisher import publish_sync
from app.payments.models import PaymentOperation
from app.payments.service import apply_provider_success, create_or_get_payment
from app.payments.states import PaymentStatus
from consumer.bootstrap import main as bootstrap_consumer
from consumer.bulkhead import reset_bulkheads
from consumer.db import SessionLocal as ConsumerSession
from consumer.models import ProcessedEvent
from consumer.pipeline import process_payment_succeeded, reset_pipeline_state
from consumer.retry_models import RetryState, RetryWork
from downstream.bootstrap import main as bootstrap_downstream
from downstream.db import SessionLocal as DownstreamSession
from downstream.models import DownstreamOperation
from experiments.experiment_006.topology import (
    DLQ_NAME,
    declare_topology_sync,
    purge_lab_queues_sync,
    queue_message_count_sync,
)
from experiments.experiment_007.dlq_recovery import (
    blind_republish_from_dlq_sync,
    controlled_replay_from_dlq_sync,
    peek_dlq_messages_sync,
)
from experiments.experiment_007.lifecycle import (
    fetch_downstream_metrics,
    reset_downstream_metrics,
    set_downstream_phase,
    start_downstream,
    start_exp007_consumer,
    stop_process,
    stop_worker,
    wait_healthy,
    wait_worker_exit,
)
from experiments.experiment_007.metrics import compose_result_metrics
from experiments.experiment_007.reconcile import reconcile_run
from provider.bootstrap import main as bootstrap_provider

RESULTS = Path(__file__).resolve().parent / "results" / "corrected"
SUSTAINED_THRESHOLD = 0.8


@dataclass
class ScenarioResult:
    scenario: str
    strategy: str
    ok: bool
    evidence: dict[str, Any]
    repetition: int = 1
    supersedes: str | None = None
    supplements: str | None = None


def _utcnow() -> str:
    return datetime.now(UTC).isoformat()


def _env_set(pairs: dict[str, str]) -> dict[str, str | None]:
    previous: dict[str, str | None] = {}
    for key, value in pairs.items():
        previous[key] = os.environ.get(key)
        os.environ[key] = value
    return previous


def _env_restore(previous: dict[str, str | None]) -> None:
    for key, value in previous.items():
        if value is None:
            os.environ.pop(key, None)
        else:
            os.environ[key] = value


def _wait_until(predicate: Any, *, timeout_s: float, interval_s: float = 0.1) -> bool:
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        if predicate():
            return True
        time.sleep(interval_s)
    return False


def _git_facts() -> dict[str, Any]:
    import subprocess

    root = Path(__file__).resolve().parents[2]

    def _run(args: list[str]) -> str:
        try:
            return subprocess.check_output(args, cwd=root, text=True).strip()
        except (subprocess.CalledProcessError, FileNotFoundError):
            return "unavailable"

    status = _run(["git", "status", "--porcelain"])
    return {
        "git_sha": _run(["git", "rev-parse", "HEAD"]),
        "working_tree_dirty": bool(status),
    }


def prepare_corrected(run_id: str, *, strategy: str, coordinated: bool = False) -> dict[str, Any]:
    reset_experiment_007_state(engine)
    bootstrap_provider()
    bootstrap_consumer()
    bootstrap_downstream()
    reset_pipeline_state()
    reset_bulkheads()
    settings = Settings()
    topology = declare_topology_sync(settings.rabbitmq_url)
    purge_lab_queues_sync(settings.rabbitmq_url)
    return {
        "run_id": run_id,
        "strategy": strategy,
        "coordinated": coordinated,
        "prepared_at": _utcnow(),
        "topology": topology,
        "evidence_folder": "corrected",
        **_git_facts(),
    }


def _make_and_publish(count: int, *, run_id: str) -> list[UUID]:
    operation_ids: list[UUID] = []
    with SessionLocal() as session:
        for i in range(count):
            payment, _ = create_or_get_payment(
                session,
                idempotency_key=f"exp007c-{run_id}-{i}",
                amount_minor=1000 + i,
                currency="USD",
                recovery_strategy="conservative",
            )
            payment.status = PaymentStatus.SUBMITTING.value
            apply_provider_success(session, payment, charge_id=uuid4())
            session.flush()
            event = build_payment_succeeded_event(
                payment_id=payment.id,
                merchant_reference=payment.merchant_reference,
                amount_minor=payment.amount_minor,
                currency=payment.currency,
                aggregate_version=payment.version,
            )
            operation_ids.append(event.event_id)
            publish_sync(event.to_broker_dict(), event_id=event.event_id)
        session.commit()
    return operation_ids


def _envelope_from_retry(event_id: UUID) -> dict[str, Any]:
    with ConsumerSession() as session:
        row = session.scalar(select(RetryWork).where(RetryWork.operation_id == event_id))
        assert row is not None
        return {
            "event_id": str(row.event_id),
            "event_type": "payment.succeeded",
            "event_version": 1,
            "aggregate_id": str(row.aggregate_id),
            "aggregate_version": row.aggregate_version,
            "occurred_at": row.created_at.isoformat(),
            "payload": {
                "payment_id": str(row.payment_id),
                "merchant_reference": "retry",
                "amount_minor": row.amount_minor,
                "currency": row.currency,
            },
        }


def _completed_count(operation_ids: list[UUID]) -> int:
    with DownstreamSession() as dsession:
        n = 0
        for oid in operation_ids:
            row = dsession.scalar(
                select(DownstreamOperation).where(DownstreamOperation.operation_id == oid)
            )
            if row is not None:
                n += 1
        return n


def _retry_work_count(*, state: str | None = None) -> int:
    with ConsumerSession() as session:
        stmt = select(func.count()).select_from(RetryWork)
        if state is not None:
            stmt = stmt.where(RetryWork.state == state)
        return int(session.scalar(stmt) or 0)


def _base_worker_env(
    run_id: str,
    *,
    strategy: str,
    coordinated: bool,
    downstream_url: str,
    extra: dict[str, str] | None = None,
) -> dict[str, str]:
    settings = Settings()
    env = {
        "DATABASE_URL": settings.database_url,
        "CONSUMER_DATABASE_URL": settings.consumer_database_url,
        "RABBITMQ_URL": settings.rabbitmq_url,
        "DOWNSTREAM_DATABASE_URL": settings.downstream_database_url,
        "DOWNSTREAM_BASE_URL": downstream_url,
        "DOWNSTREAM_LAB": "true",
        "EXPERIMENT_007_LAB": "true",
        "EXPERIMENT_007_RUN_ID": run_id,
        "EXPERIMENT_007_CHECKPOINT_DIR": "/tmp/eba-exp007",
        "CONSUMER_PIPELINE": "downstream",
        "RECOVERY_STRATEGY": strategy,
        "COORDINATED_PROBES": "true" if coordinated else "false",
        "BREAKER_MINIMUM_REQUESTS": "2",
        "BREAKER_FAILURE_THRESHOLD": "0.5",
        "BREAKER_OPEN_SECONDS": "0.5",
        "BREAKER_HALF_OPEN_MAX_PROBES": "1",
        "BREAKER_WINDOW_SECONDS": "8",
        "PER_OP_RETRY_BUDGET": "8",
        "RETRY_BASE_DELAY_MS": "30",
        "RETRY_MAX_DELAY_MS": "200",
        "RETRY_DEADLINE_MS": "20000",
        "DOWNSTREAM_HTTP_TIMEOUT_S": "0.2",
        "RABBITMQ_PREFETCH": "2",
        "BULKHEAD_FRESH": "2",
        "BULKHEAD_RETRY": "2",
        "BULKHEAD_PROBE": "1",
    }
    if extra:
        env.update(extra)
    return env


def _run_multiprocess_half_open(
    *,
    scenario: str,
    coordinated: bool,
    offered: int = 16,
    workers: int = 4,
    recovering_capacity: int = 1,
    repetition: int = 1,
) -> ScenarioResult:
    run_id = f"{scenario}-{uuid4().hex[:8]}"
    prep = prepare_corrected(run_id, strategy="breaker", coordinated=coordinated)
    log_dir = RESULTS / run_id
    log_dir.mkdir(parents=True, exist_ok=True)
    settings = Settings()
    previous = _env_set(
        {
            "EXPERIMENT_007_LAB": "true",
            "EXPERIMENT_007_RUN_ID": run_id,
            "RECOVERY_STRATEGY": "breaker",
            "COORDINATED_PROBES": "true" if coordinated else "false",
            "CONSUMER_PIPELINE": "downstream",
        }
    )
    downstream = start_downstream(
        env={
            "DOWNSTREAM_LAB": "true",
            "DOWNSTREAM_DATABASE_URL": settings.downstream_database_url,
            "DOWNSTREAM_MAX_CONCURRENCY": "2",
            "DOWNSTREAM_RECOVERING_CAPACITY": str(recovering_capacity),
        },
        log_dir=log_dir,
        run_id=run_id,
    )
    workers_proc = []
    try:
        wait_healthy(downstream.base_url, path="/downstream/health", timeout_s=20.0)
        reset_downstream_metrics(downstream.base_url)
        set_downstream_phase(
            downstream.base_url,
            phase="unavailable",
            fault_mode="unavailable",
            max_concurrency=2,
            recovering_capacity=recovering_capacity,
        )
        env = _base_worker_env(
            run_id,
            strategy="breaker",
            coordinated=coordinated,
            downstream_url=downstream.base_url,
        )
        for i in range(workers):
            workers_proc.append(
                start_exp007_consumer(
                    env=env,
                    log_dir=log_dir,
                    run_id=run_id,
                    owner=f"mp-{i}",
                )
            )
        operation_ids = _make_and_publish(offered, run_id=run_id)
        scheduled = _wait_until(
            lambda: _retry_work_count() >= offered // 2,
            timeout_s=25.0,
        )
        time.sleep(0.8)
        metrics_outage = fetch_downstream_metrics(downstream.base_url)

        recovery_started_at = _utcnow()
        recovery_t0 = time.perf_counter()
        set_downstream_phase(
            downstream.base_url,
            phase="recovering",
            fault_mode="recovering",
            max_concurrency=2,
            recovering_capacity=recovering_capacity,
        )
        first_effect_at = None
        first_completion_ms = None
        sustained_ms = None
        deadline = time.time() + 8.0
        while time.time() < deadline:
            done = _completed_count(operation_ids)
            if done >= 1 and first_effect_at is None:
                first_effect_at = _utcnow()
                first_completion_ms = (time.perf_counter() - recovery_t0) * 1000.0
            if done >= int(offered * SUSTAINED_THRESHOLD) and sustained_ms is None:
                sustained_ms = (time.perf_counter() - recovery_t0) * 1000.0
                break
            time.sleep(0.1)
        metrics_recovering = fetch_downstream_metrics(downstream.base_url)

        set_downstream_phase(
            downstream.base_url,
            phase="healthy",
            fault_mode="healthy",
            max_concurrency=4,
        )
        drained = _wait_until(
            lambda: _completed_count(operation_ids) >= offered
            or (
                queue_message_count_sync(settings.rabbitmq_url) == 0
                and _retry_work_count(state=RetryState.SCHEDULED.value) == 0
                and _retry_work_count(state=RetryState.READY.value) == 0
                and _retry_work_count(state=RetryState.CLAIMED.value) == 0
            ),
            timeout_s=25.0,
        )
        backlog_drain_ms = (time.perf_counter() - recovery_t0) * 1000.0
        if sustained_ms is None and _completed_count(operation_ids) >= int(
            offered * SUSTAINED_THRESHOLD
        ):
            sustained_ms = backlog_drain_ms

        time.sleep(0.5)
        final_metrics = fetch_downstream_metrics(downstream.base_url)
        reconciliation = reconcile_run(operation_ids=operation_ids)
        completed = int(reconciliation["classes"].get("COMPLETED", 0))
        unresolved = offered - completed
        worker_info = [
            {
                "name": w.name,
                "pid": w.pid,
                "exit_code": w.process.poll(),
                "log_path": str(w.log_path),
            }
            for w in workers_proc
        ]
        metrics = compose_result_metrics(
            offered=offered,
            completed=completed,
            unresolved=unresolved,
            downstream=final_metrics,
            dlq_count=queue_message_count_sync(settings.rabbitmq_url, DLQ_NAME),
            duplicate_business_effects=int(reconciliation["duplicate_business_effects"]),
            recovery_duration_ms=round(backlog_drain_ms, 3),
            backlog_remaining=unresolved,
            reconciliation_status="ok"
            if reconciliation["duplicate_business_effects"] == 0
            else "duplicate_effects",
            recovery_started_at=recovery_started_at,
            first_effect_at=first_effect_at,
            first_completion_at=first_effect_at,
            time_to_first_effect_ms=None
            if first_completion_ms is None
            else round(first_completion_ms, 3),
            time_to_first_completion_ms=None
            if first_completion_ms is None
            else round(first_completion_ms, 3),
            time_to_sustained_completion_ms=None
            if sustained_ms is None
            else round(sustained_ms, 3),
            sustained_threshold=SUSTAINED_THRESHOLD,
            backlog_drain_ms=round(backlog_drain_ms, 3),
            peak_downstream_concurrency=int(final_metrics.get("peak_concurrency") or 0),
        )
        peak = int(final_metrics.get("peak_concurrency") or 0)
        evidence = {
            **prep,
            **metrics,
            "workers": workers,
            "worker_processes": worker_info,
            "recovering_capacity": recovering_capacity,
            "scheduled_during_outage": scheduled,
            "drained": drained,
            "downstream_outage": metrics_outage,
            "downstream_recovering": metrics_recovering,
            "downstream_final": final_metrics,
            "reconciliation": reconciliation,
            "peak_concurrency_ge_2": peak >= 2,
            "supplements": "historical matrix G/H (in-process owners)",
            "config_snapshot": {
                "offered": offered,
                "workers": workers,
                "coordinated": coordinated,
                "recovering_capacity": recovering_capacity,
                "breaker_open_seconds": 0.5,
                "prefetch": 2,
                "sustained_threshold": SUSTAINED_THRESHOLD,
            },
        }
        ok = (
            metrics["duplicate_business_effects"] == 0
            and len(worker_info) == workers
            and all(w["pid"] for w in worker_info)
            and int(final_metrics.get("total_http_requests") or 0) >= offered
        )
        return ScenarioResult(
            scenario,
            "breaker_multiprocess_coordinated" if coordinated else "breaker_multiprocess_local",
            ok,
            evidence,
            repetition,
            supplements="matrix-G/H",
        )
    finally:
        for w in workers_proc:
            stop_worker(w)
        stop_process(downstream)
        _env_restore(previous)
        reset_pipeline_state()


def scenario_g_multiprocess(*, repetition: int = 1) -> ScenarioResult:
    return _run_multiprocess_half_open(
        scenario="G", coordinated=False, repetition=repetition
    )


def scenario_h_multiprocess(*, repetition: int = 1) -> ScenarioResult:
    return _run_multiprocess_half_open(
        scenario="H", coordinated=True, repetition=repetition
    )


def scenario_r_rabbitmq_crash_recovery(*, repetition: int = 1) -> ScenarioResult:
    run_id = f"R-{uuid4().hex[:8]}"
    prep = prepare_corrected(run_id, strategy="backoff")
    log_dir = RESULTS / run_id
    log_dir.mkdir(parents=True, exist_ok=True)
    settings = Settings()
    previous = _env_set(
        {
            "EXPERIMENT_007_LAB": "true",
            "EXPERIMENT_007_RUN_ID": run_id,
            "EXPERIMENT_007_CHECKPOINT_DIR": "/tmp/eba-exp007",
            "CONSUMER_PIPELINE": "downstream",
            "RECOVERY_STRATEGY": "backoff",
        }
    )
    downstream = start_downstream(
        env={
            "DOWNSTREAM_LAB": "true",
            "DOWNSTREAM_DATABASE_URL": settings.downstream_database_url,
        },
        log_dir=log_dir,
        run_id=run_id,
    )
    consumer1 = None
    consumer2 = None
    try:
        wait_healthy(downstream.base_url, path="/downstream/health", timeout_s=20.0)
        reset_downstream_metrics(downstream.base_url)
        set_downstream_phase(downstream.base_url, phase="unavailable", fault_mode="unavailable")
        operation_ids = _make_and_publish(1, run_id=run_id)
        event_id = operation_ids[0]
        env = _base_worker_env(
            run_id,
            strategy="backoff",
            coordinated=False,
            downstream_url=downstream.base_url,
            extra={
                "EXPERIMENT_007_CRASH_AFTER": "CONSUMER_AFTER_RETRY_SCHEDULE_COMMIT",
                "EXPERIMENT_007_CRASH_EVENT_ID": str(event_id),
                "PER_OP_RETRY_BUDGET": "6",
            },
        )
        consumer1 = start_exp007_consumer(
            env=env, log_dir=log_dir, run_id=run_id, owner="crash-1"
        )
        exit_code = wait_worker_exit(consumer1, timeout_s=30.0)
        checkpoint = checkpoint_dir(run_id) / "CONSUMER_AFTER_RETRY_SCHEDULE_COMMIT.json"
        with ConsumerSession() as session:
            work = session.scalar(
                select(RetryWork).where(RetryWork.operation_id == event_id)
            )
            retry_before = None if work is None else {
                "state": work.state,
                "attempt_count": work.attempt_count,
                "operation_id": str(work.operation_id),
            }
            active_retries = session.scalar(
                select(func.count())
                .select_from(RetryWork)
                .where(RetryWork.operation_id == event_id)
            )
        env2 = _base_worker_env(
            run_id,
            strategy="backoff",
            coordinated=False,
            downstream_url=downstream.base_url,
        )
        set_downstream_phase(downstream.base_url, phase="healthy", fault_mode="healthy")
        recovery_started_at = _utcnow()
        t0 = time.perf_counter()
        consumer2 = start_exp007_consumer(
            env=env2, log_dir=log_dir, run_id=f"{run_id}-r", owner="crash-2"
        )
        completed = _wait_until(
            lambda: _completed_count(operation_ids) == 1, timeout_s=30.0
        )
        ttfe = (time.perf_counter() - t0) * 1000.0
        time.sleep(0.3)
        stop_worker(consumer2)
        with DownstreamSession() as dsession:
            effects = list(
                dsession.scalars(
                    select(DownstreamOperation).where(
                        DownstreamOperation.operation_id == event_id
                    )
                )
            )
        with ConsumerSession() as session:
            works = list(
                session.scalars(select(RetryWork).where(RetryWork.operation_id == event_id))
            )
            processed = session.get(ProcessedEvent, event_id)
        reconciliation = reconcile_run(operation_ids=operation_ids)
        final_metrics = fetch_downstream_metrics(downstream.base_url)
        metrics = compose_result_metrics(
            offered=1,
            completed=int(reconciliation["classes"].get("COMPLETED", 0)),
            unresolved=1 - int(reconciliation["classes"].get("COMPLETED", 0)),
            downstream=final_metrics,
            duplicate_business_effects=int(reconciliation["duplicate_business_effects"]),
            recovery_started_at=recovery_started_at,
            time_to_first_effect_ms=round(ttfe, 3) if completed else None,
            time_to_first_completion_ms=round(ttfe, 3) if completed else None,
            sustained_threshold=1.0,
            reconciliation_status="ok"
            if reconciliation["duplicate_business_effects"] == 0
            else "duplicate_effects",
        )
        evidence = {
            **prep,
            **metrics,
            "event_id": str(event_id),
            "consumer1_pid": consumer1.pid,
            "consumer1_exit": exit_code,
            "consumer2_pid": None if consumer2 is None else consumer2.pid,
            "checkpoint_exists": checkpoint.exists(),
            "checkpoint_path": str(checkpoint),
            "retry_before_restart": retry_before,
            "retry_row_count": int(active_retries or 0),
            "effects_count": len(effects),
            "processed_present": processed is not None,
            "works_after": [
                {"state": w.state, "attempt_count": w.attempt_count} for w in works
            ],
            "reconciliation": reconciliation,
            "hard_crash_exit_77": exit_code == 77,
            "supplements": "matrix lacked RabbitMQ crash cell",
        }
        ok = (
            exit_code == 77
            and checkpoint.exists()
            and retry_before is not None
            and int(active_retries or 0) == 1
            and completed
            and len(effects) == 1
            and reconciliation["duplicate_business_effects"] == 0
        )
        return ScenarioResult(
            "R",
            "rabbitmq_schedule_crash_recovery",
            ok,
            evidence,
            repetition,
            supplements="new-corrected",
        )
    finally:
        if consumer1 is not None:
            stop_worker(consumer1)
        if consumer2 is not None:
            stop_worker(consumer2)
        stop_process(downstream)
        _env_restore(previous)
        reset_pipeline_state()


def scenario_d_physical_dlq(*, repetition: int = 1) -> ScenarioResult:
    """Physical DLX/DLQ with durable park intent, blind unsafe replay, controlled recovery."""
    run_id = f"D-{uuid4().hex[:8]}"
    prep = prepare_corrected(run_id, strategy="controlled")
    log_dir = RESULTS / run_id
    log_dir.mkdir(parents=True, exist_ok=True)
    settings = Settings()
    previous = _env_set(
        {
            "EXPERIMENT_007_LAB": "true",
            "EXPERIMENT_007_RUN_ID": run_id,
            "CONSUMER_PIPELINE": "downstream",
            "CONSUMER_DLQ_AFTER_PARK": "true",
            "RECOVERY_STRATEGY": "controlled",
        }
    )
    downstream = start_downstream(
        env={
            "DOWNSTREAM_LAB": "true",
            "DOWNSTREAM_DATABASE_URL": settings.downstream_database_url,
        },
        log_dir=log_dir,
        run_id=run_id,
    )
    consumer = None
    consumer2 = None
    try:
        wait_healthy(downstream.base_url, path="/downstream/health", timeout_s=20.0)
        reset_downstream_metrics(downstream.base_url)
        set_downstream_phase(
            downstream.base_url,
            phase="healthy",
            fault_mode="permanent_business_failure",
        )
        operation_ids = _make_and_publish(1, run_id=run_id)
        event_id = operation_ids[0]
        env = _base_worker_env(
            run_id,
            strategy="controlled",
            coordinated=False,
            downstream_url=downstream.base_url,
            extra={"CONSUMER_DLQ_AFTER_PARK": "true"},
        )
        consumer = start_exp007_consumer(
            env=env, log_dir=log_dir, run_id=run_id, owner="dlq-1"
        )
        moved = _wait_until(
            lambda: queue_message_count_sync(settings.rabbitmq_url, DLQ_NAME) >= 1
            and _retry_work_count(state=RetryState.PARKED.value) >= 1,
            timeout_s=25.0,
        )
        stop_worker(consumer)
        consumer = None
        dlq_count = queue_message_count_sync(settings.rabbitmq_url, DLQ_NAME)
        parked = _retry_work_count(state=RetryState.PARKED.value)
        peeked = peek_dlq_messages_sync(settings.rabbitmq_url, limit=5)

        before_blind = fetch_downstream_metrics(downstream.base_url)
        blind = blind_republish_from_dlq_sync(
            settings.rabbitmq_url, event_id=str(event_id)
        )
        # Keep permanent mode for unsafe replay amplification / re-park.
        consumer_blind = start_exp007_consumer(
            env=env, log_dir=log_dir, run_id=f"{run_id}-blind", owner="dlq-blind"
        )
        _wait_until(
            lambda: queue_message_count_sync(settings.rabbitmq_url, DLQ_NAME) >= 1,
            timeout_s=20.0,
        )
        stop_worker(consumer_blind)
        after_blind = fetch_downstream_metrics(downstream.base_url)

        # Ensure DLQ populated for controlled replay.
        if queue_message_count_sync(settings.rabbitmq_url, DLQ_NAME) < 1:
            set_downstream_phase(
                downstream.base_url,
                phase="healthy",
                fault_mode="permanent_business_failure",
            )
            publish_sync(_envelope_from_retry(event_id), event_id=str(event_id))
            ctmp = start_exp007_consumer(
                env=env, log_dir=log_dir, run_id=f"{run_id}-repark", owner="dlq-repark"
            )
            _wait_until(
                lambda: queue_message_count_sync(settings.rabbitmq_url, DLQ_NAME) >= 1,
                timeout_s=20.0,
            )
            stop_worker(ctmp)

        set_downstream_phase(downstream.base_url, phase="healthy", fault_mode="healthy")
        controlled = controlled_replay_from_dlq_sync(
            settings.rabbitmq_url,
            operation_id=event_id,
            authorized_by="operator-dlq",
            reason="corrected_physical_dlq_replay",
        )
        consumer2 = start_exp007_consumer(
            env=_base_worker_env(
                run_id,
                strategy="controlled",
                coordinated=False,
                downstream_url=downstream.base_url,
                extra={"CONSUMER_DLQ_AFTER_PARK": "false"},
            ),
            log_dir=log_dir,
            run_id=f"{run_id}-ok",
            owner="dlq-ok",
        )
        completed = _wait_until(
            lambda: _completed_count(operation_ids) == 1, timeout_s=30.0
        )
        stop_worker(consumer2)
        consumer2 = None
        reconciliation = reconcile_run(operation_ids=operation_ids)
        final_metrics = fetch_downstream_metrics(downstream.base_url)
        with DownstreamSession() as dsession:
            effects = list(
                dsession.scalars(
                    select(DownstreamOperation).where(
                        DownstreamOperation.operation_id == event_id
                    )
                )
            )
        metrics = compose_result_metrics(
            offered=1,
            completed=int(reconciliation["classes"].get("COMPLETED", 0)),
            unresolved=1 - int(reconciliation["classes"].get("COMPLETED", 0)),
            downstream=final_metrics,
            dlq_count=queue_message_count_sync(settings.rabbitmq_url, DLQ_NAME),
            duplicate_business_effects=int(reconciliation["duplicate_business_effects"]),
            replay_http_attempts=max(
                0,
                int(final_metrics.get("total_http_requests") or 0)
                - int(before_blind.get("total_http_requests") or 0),
            ),
            reconciliation_status="ok"
            if reconciliation["duplicate_business_effects"] == 0
            else "duplicate_effects",
        )
        evidence = {
            **prep,
            **metrics,
            "poison_routed_to_dlq": moved,
            "dlq_count_after_park": dlq_count,
            "postgres_parked_count": parked,
            "dlq_peek": peeked[:3],
            "blind_replay": blind,
            "blind_http_delta": int(after_blind.get("total_http_requests") or 0)
            - int(before_blind.get("total_http_requests") or 0),
            "controlled_replay": controlled,
            "effects_count": len(effects),
            "completed": completed,
            "reconciliation": reconciliation,
            "classic_queue_limitation": (
                "single-node classic queue; not production-grade replicated durability"
            ),
            "supplements": "matrix E/F used parking abstraction only",
        }
        ok = (
            moved
            and dlq_count >= 1
            and parked >= 1
            and controlled.get("found") is True
            and completed
            and len(effects) == 1
            and reconciliation["duplicate_business_effects"] == 0
        )
        return ScenarioResult(
            "D",
            "physical_dlq_controlled_replay",
            ok,
            evidence,
            repetition,
            supplements="matrix-E/F",
        )
    finally:
        if consumer is not None:
            stop_worker(consumer)
        if consumer2 is not None:
            stop_worker(consumer2)
        stop_process(downstream)
        _env_restore(previous)
        reset_pipeline_state()


def scenario_u_commit_then_timeout(*, repetition: int = 1) -> ScenarioResult:
    run_id = f"U-{uuid4().hex[:8]}"
    prep = prepare_corrected(run_id, strategy="backoff")
    log_dir = RESULTS / run_id
    log_dir.mkdir(parents=True, exist_ok=True)
    settings = Settings()
    previous = _env_set(
        {
            "EXPERIMENT_007_LAB": "true",
            "EXPERIMENT_007_RUN_ID": run_id,
            "CONSUMER_PIPELINE": "downstream",
            "RECOVERY_STRATEGY": "backoff",
            "DOWNSTREAM_HTTP_TIMEOUT_S": "0.05",
        }
    )
    downstream = start_downstream(
        env={
            "DOWNSTREAM_LAB": "true",
            "DOWNSTREAM_DATABASE_URL": settings.downstream_database_url,
            "DOWNSTREAM_COMMIT_TIMEOUT_DELAY_MS": "400",
        },
        log_dir=log_dir,
        run_id=run_id,
    )
    try:
        wait_healthy(downstream.base_url, path="/downstream/health", timeout_s=20.0)
        reset_downstream_metrics(downstream.base_url)
        set_downstream_phase(
            downstream.base_url,
            phase="healthy",
            fault_mode="commit_then_timeout",
        )
        os.environ["DOWNSTREAM_BASE_URL"] = downstream.base_url
        os.environ["DOWNSTREAM_HTTP_TIMEOUT_S"] = "0.05"
        operation_ids = _make_and_publish(1, run_id=run_id)
        with SessionLocal() as session:
            payment = session.scalar(
                select(PaymentOperation).where(
                    PaymentOperation.idempotency_key == f"exp007c-{run_id}-0"
                )
            )
            assert payment is not None
            event = build_payment_succeeded_event(
                payment_id=payment.id,
                merchant_reference=payment.merchant_reference,
                amount_minor=payment.amount_minor,
                currency=payment.currency,
                aggregate_version=payment.version,
            )
            envelope = event.to_broker_dict()
            event_id = event.event_id
            operation_ids = [event_id]

        with ConsumerSession() as session:
            result = process_payment_succeeded(
                session, envelope, owner="unknown-1", traffic_class="fresh"
            )
            first_outcome = result.outcome
            first_detail = result.detail

        with ConsumerSession() as session:
            work = session.scalar(
                select(RetryWork).where(RetryWork.operation_id == event_id)
            )
            unknown_state = None if work is None else work.state

        time.sleep(0.6)
        with DownstreamSession() as dsession:
            effect_after_timeout = dsession.scalar(
                select(DownstreamOperation).where(
                    DownstreamOperation.operation_id == event_id
                )
            )

        with ConsumerSession() as session:
            second = process_payment_succeeded(
                session, envelope, owner="unknown-2", traffic_class="retry"
            )
        with DownstreamSession() as dsession:
            effects = list(
                dsession.scalars(
                    select(DownstreamOperation).where(
                        DownstreamOperation.operation_id == event_id
                    )
                )
            )
        reconciliation = reconcile_run(operation_ids=operation_ids)
        final_metrics = fetch_downstream_metrics(downstream.base_url)
        metrics = compose_result_metrics(
            offered=1,
            completed=int(reconciliation["classes"].get("COMPLETED", 0)),
            unresolved=1 - int(reconciliation["classes"].get("COMPLETED", 0)),
            downstream=final_metrics,
            duplicate_business_effects=int(reconciliation["duplicate_business_effects"]),
            reconciliation_status="ok"
            if reconciliation["duplicate_business_effects"] == 0
            else "duplicate_effects",
        )
        evidence = {
            **prep,
            **metrics,
            "first_outcome": first_outcome,
            "first_detail": first_detail,
            "unknown_or_completed_first": first_outcome
            in {"unknown", "completed", "scheduled"},
            "retry_state_after_first": unknown_state,
            "effect_exists_after_timeout": effect_after_timeout is not None,
            "second_outcome": second.outcome,
            "second_detail": second.detail,
            "effects_count": len(effects),
            "reconciliation": reconciliation,
            "timeout_not_treated_as_failed": first_outcome != "parked",
            "supplements": "matrix lacked UNKNOWN cell",
        }
        ok = (
            effect_after_timeout is not None
            and len(effects) == 1
            and reconciliation["classes"].get("COMPLETED", 0) == 1
            and reconciliation["duplicate_business_effects"] == 0
            and first_outcome != "parked"
        )
        return ScenarioResult(
            "U",
            "commit_then_timeout_unknown",
            ok,
            evidence,
            repetition,
            supplements="new-corrected",
        )
    finally:
        stop_process(downstream)
        _env_restore(previous)
        reset_pipeline_state()


CORRECTED_RUNNERS = {
    "G": scenario_g_multiprocess,
    "H": scenario_h_multiprocess,
    "R": scenario_r_rabbitmq_crash_recovery,
    "D": scenario_d_physical_dlq,
    "U": scenario_u_commit_then_timeout,
}


def run_corrected_scenario(name: str, *, repetition: int = 1) -> ScenarioResult:
    key = name.strip().upper()
    if key not in CORRECTED_RUNNERS:
        raise ValueError(f"unknown corrected scenario {name!r}")
    return CORRECTED_RUNNERS[key](repetition=repetition)
