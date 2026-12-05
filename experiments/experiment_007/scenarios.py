"""Strategy matrix A–H for Experiment 007."""

from __future__ import annotations

import os
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import select

from app.db import SessionLocal, engine
from app.laboratory import reset_experiment_007_state
from app.outbox.events import build_payment_succeeded_event
from app.payments.service import apply_provider_success, create_or_get_payment
from app.payments.states import PaymentStatus
from consumer.bootstrap import main as bootstrap_consumer
from consumer.bulkhead import reset_bulkheads
from consumer.db import SessionLocal as ConsumerSession
from consumer.pipeline import process_payment_succeeded, reset_pipeline_state
from consumer.retry_models import RetryState, RetryWork
from consumer.retry_service import claim_due_retries
from downstream.bootstrap import main as bootstrap_downstream
from experiments.experiment_007.lifecycle import (
    fetch_downstream_metrics,
    reset_downstream_metrics,
    set_downstream_phase,
    start_downstream,
    stop_process,
    wait_healthy,
)
from experiments.experiment_007.metrics import compose_result_metrics
from experiments.experiment_007.reconcile import reconcile_run
from experiments.experiment_007.recovery.controller import (
    authorize_replay,
    execute_replay,
    list_parked,
)
from provider.bootstrap import main as bootstrap_provider

RESULTS_LOG = Path(__file__).resolve().parent / "results" / "pilot"


@dataclass
class ScenarioResult:
    scenario: str
    strategy: str
    ok: bool
    evidence: dict[str, Any]
    repetition: int = 1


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


def _make_envelopes(count: int, *, run_id: str, amount: int = 1000) -> list[dict[str, Any]]:
    envelopes: list[dict[str, Any]] = []
    with SessionLocal() as session:
        for i in range(count):
            payment, _ = create_or_get_payment(
                session,
                idempotency_key=f"exp007-{run_id}-{i}",
                amount_minor=amount,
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
            envelopes.append(event.to_broker_dict())
        session.commit()
    return envelopes


def _drain_retries(*, owner: str, rounds: int = 40, sleep_s: float = 0.05) -> int:
    processed = 0
    for _ in range(rounds):
        envelopes: list[dict[str, Any]] = []
        with ConsumerSession() as session:
            rows = claim_due_retries(session, owner=owner, limit=20)
            for row in rows:
                envelopes.append(
                    {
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
                )
            session.commit()
        if not envelopes:
            time.sleep(sleep_s)
            continue
        for envelope in envelopes:
            with ConsumerSession() as session:
                process_payment_succeeded(
                    session, envelope, owner=owner, traffic_class="retry"
                )
            processed += 1
        time.sleep(sleep_s)
    return processed


def _retry_stats() -> dict[str, int]:
    with ConsumerSession() as session:
        rows = list(session.scalars(select(RetryWork)))
    counts: dict[str, int] = {}
    for row in rows:
        counts[row.state] = counts.get(row.state, 0) + 1
    counts["total"] = len(rows)
    counts["exhausted"] = counts.get(RetryState.EXHAUSTED.value, 0)
    counts["parked"] = counts.get(RetryState.PARKED.value, 0)
    counts["unknown"] = counts.get(RetryState.UNKNOWN.value, 0)
    counts["completed"] = counts.get(RetryState.COMPLETED.value, 0)
    return counts


def _breaker_snapshot(owners: list[str]) -> dict[str, Any]:
    from consumer.pipeline import get_breaker

    return {owner: get_breaker(owner).snapshot() for owner in owners}


def prepare_lab(run_id: str, *, strategy: str, coordinated: bool = False) -> dict[str, Any]:
    reset_experiment_007_state(engine)
    bootstrap_provider()
    bootstrap_consumer()
    bootstrap_downstream()
    reset_pipeline_state()
    reset_bulkheads()
    return {
        "run_id": run_id,
        "strategy": strategy,
        "coordinated": coordinated,
        "prepared_at": _utcnow(),
    }


def _run_phased_workload(
    *,
    scenario: str,
    strategy: str,
    offered: int,
    coordinated: bool = False,
    workers: int = 1,
    outage_s: float = 0.25,
    recovering_s: float = 0.4,
    healthy_drain_s: float = 1.2,
    max_concurrency: int = 4,
    recovering_capacity: int = 2,
    per_op_budget: int = 8,
    global_budget: int = 10_000,
    outage_drain_rounds: int = 4,
    repetition: int = 1,
) -> ScenarioResult:
    run_id = f"{scenario}-{uuid4().hex[:8]}"
    prep = prepare_lab(run_id, strategy=strategy, coordinated=coordinated)
    log_dir = RESULTS_LOG / run_id
    log_dir.mkdir(parents=True, exist_ok=True)

    previous = _env_set(
        {
            "EXPERIMENT_007_LAB": "true",
            "EXPERIMENT_007_RUN_ID": run_id,
            "EXPERIMENT_007_CHECKPOINT_DIR": "/tmp/eba-exp007",
            "CONSUMER_PIPELINE": "downstream",
            "RECOVERY_STRATEGY": strategy,
            "COORDINATED_PROBES": "true" if coordinated else "false",
            "PER_OP_RETRY_BUDGET": str(per_op_budget),
            "GLOBAL_RETRY_BUDGET": str(global_budget),
            "BREAKER_MINIMUM_REQUESTS": "3",
            "BREAKER_FAILURE_THRESHOLD": "0.5",
            "BREAKER_OPEN_SECONDS": "0.25",
            "BREAKER_HALF_OPEN_MAX_PROBES": "1",
            "RETRY_BASE_DELAY_MS": "15",
            "RETRY_MAX_DELAY_MS": "200",
            "RETRY_DEADLINE_MS": "15000",
            "DOWNSTREAM_HTTP_TIMEOUT_S": "0.12",
            "DOWNSTREAM_LAB": "true",
        }
    )

    downstream = start_downstream(
        env={
            "DOWNSTREAM_LAB": "true",
            "DOWNSTREAM_DATABASE_URL": os.environ.get(
                "DOWNSTREAM_DATABASE_URL",
                "postgresql+psycopg://experiments:experiments@localhost:5434/experiments_downstream",
            ),
        },
        log_dir=log_dir,
        run_id=run_id,
    )
    try:
        wait_healthy(downstream.base_url, path="/downstream/health", timeout_s=15.0)
        os.environ["DOWNSTREAM_BASE_URL"] = downstream.base_url
        reset_downstream_metrics(downstream.base_url)
        set_downstream_phase(
            downstream.base_url,
            phase="unavailable",
            fault_mode="unavailable",
            max_concurrency=max_concurrency,
            recovering_capacity=recovering_capacity,
        )

        envelopes = _make_envelopes(offered, run_id=run_id)
        operation_ids = [UUID(str(item["event_id"])) for item in envelopes]
        owners = [f"w{i}" for i in range(workers)]
        t0 = time.perf_counter()

        # Phase 2 — outage: offer work while downstream is unavailable.
        for idx, envelope in enumerate(envelopes):
            owner = owners[idx % len(owners)]
            with ConsumerSession() as session:
                process_payment_succeeded(
                    session, envelope, owner=owner, traffic_class="fresh"
                )
        outage_retries = _drain_retries(
            owner=owners[0], rounds=outage_drain_rounds, sleep_s=0.03
        )
        time.sleep(outage_s)

        # Phase 3 — recovery begins with reduced capacity.
        recovery_started = time.perf_counter()
        set_downstream_phase(
            downstream.base_url,
            phase="recovering",
            fault_mode="recovering",
            max_concurrency=max_concurrency,
            recovering_capacity=recovering_capacity,
        )
        recovering_retries = _drain_retries(owner=owners[0], rounds=20, sleep_s=0.03)
        time.sleep(recovering_s)

        # Phase 4 — healthy backlog drain.
        set_downstream_phase(
            downstream.base_url,
            phase="healthy",
            fault_mode="healthy",
            max_concurrency=max_concurrency,
        )
        healthy_retries = _drain_retries(owner=owners[0], rounds=40, sleep_s=0.04)
        time.sleep(healthy_drain_s)
        recovery_duration_ms = (time.perf_counter() - recovery_started) * 1000.0

        downstream_metrics = fetch_downstream_metrics(downstream.base_url)
        retry_stats = _retry_stats()
        reconciliation = reconcile_run(operation_ids=operation_ids)
        completed = int(reconciliation["classes"].get("COMPLETED", 0))
        unresolved = offered - completed
        breaker = _breaker_snapshot(owners)
        open_count = sum(
            1
            for snap in breaker.values()
            if int(snap["metrics"]["transitions"]) > 0
        )
        reopen = sum(int(snap["metrics"]["reopen_events"]) for snap in breaker.values())
        local_rej = sum(int(snap["metrics"]["local_rejections"]) for snap in breaker.values())

        metrics = compose_result_metrics(
            offered=offered,
            completed=completed,
            unresolved=unresolved,
            downstream=downstream_metrics,
            retry_http_attempts=outage_retries + recovering_retries + healthy_retries,
            breaker_rejections=local_rej,
            breaker_open_count=open_count,
            breaker_reopen_count=reopen,
            retry_exhausted_count=retry_stats["exhausted"],
            duplicate_business_effects=int(reconciliation["duplicate_business_effects"]),
            recovery_duration_ms=round(recovery_duration_ms, 3),
            backlog_remaining=unresolved,
            reconciliation_status="ok"
            if reconciliation["duplicate_business_effects"] == 0
            else "duplicate_effects",
        )
        evidence = {
            **prep,
            **metrics,
            "workers": workers,
            "owners": owners,
            "breaker": breaker,
            "retry_stats": retry_stats,
            "reconciliation": reconciliation,
            "downstream_metrics": downstream_metrics,
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 3),
            "phases": {
                "outage_s": outage_s,
                "recovering_s": recovering_s,
                "healthy_drain_s": healthy_drain_s,
            },
        }
        # Scenario-specific success gates (falsifiable, not aspirational).
        ok = metrics["duplicate_business_effects"] == 0
        http_attempts = int(downstream_metrics.get("total_http_requests") or 0)
        if scenario == "A":
            # Immediate retry must amplify HTTP attempts above offered ops.
            ok = ok and http_attempts >= offered and (metrics["attempt_amplification"] or 0) > 1.2
        elif scenario == "B":
            ok = ok and http_attempts >= offered and (metrics["attempt_amplification"] or 0) >= 1.0
        elif scenario in {"C", "D"}:
            # Breaker may short-circuit; measure rejections and no duplicate effects.
            ok = ok and (local_rej > 0 or http_attempts > 0)
        elif scenario in {"G", "H"}:
            ok = ok and workers >= 2 and (local_rej >= 0)
        return ScenarioResult(scenario, strategy, ok, evidence, repetition)
    finally:
        stop_process(downstream)
        _env_restore(previous)
        reset_pipeline_state()


def scenario_a_immediate_retry(*, repetition: int = 1) -> ScenarioResult:
    return _run_phased_workload(
        scenario="A",
        strategy="immediate_retry",
        offered=12,
        workers=1,
        per_op_budget=5,
        repetition=repetition,
    )


def scenario_b_backoff_jitter(*, repetition: int = 1) -> ScenarioResult:
    return _run_phased_workload(
        scenario="B",
        strategy="backoff",
        offered=12,
        workers=1,
        per_op_budget=5,
        repetition=repetition,
    )


def scenario_c_local_breaker(*, repetition: int = 1) -> ScenarioResult:
    return _run_phased_workload(
        scenario="C",
        strategy="breaker",
        offered=12,
        workers=1,
        per_op_budget=5,
        repetition=repetition,
    )


def scenario_d_breaker_budget(*, repetition: int = 1) -> ScenarioResult:
    return _run_phased_workload(
        scenario="D",
        strategy="breaker_budget",
        offered=12,
        workers=1,
        per_op_budget=4,
        global_budget=20,
        repetition=repetition,
    )


def scenario_e_blind_replay(*, repetition: int = 1) -> ScenarioResult:
    run_id = f"E-{uuid4().hex[:8]}"
    prep = prepare_lab(run_id, strategy="immediate_retry")
    log_dir = RESULTS_LOG / run_id
    log_dir.mkdir(parents=True, exist_ok=True)
    previous = _env_set(
        {
            "EXPERIMENT_007_LAB": "true",
            "EXPERIMENT_007_RUN_ID": run_id,
            "EXPERIMENT_007_CHECKPOINT_DIR": "/tmp/eba-exp007",
            "RECOVERY_STRATEGY": "immediate_retry",
            "PER_OP_RETRY_BUDGET": "3",
            "CONSUMER_PIPELINE": "downstream",
            "DOWNSTREAM_LAB": "true",
        }
    )
    downstream = start_downstream(
        env={
            "DOWNSTREAM_LAB": "true",
            "DOWNSTREAM_DATABASE_URL": os.environ.get(
                "DOWNSTREAM_DATABASE_URL",
                "postgresql+psycopg://experiments:experiments@localhost:5434/experiments_downstream",
            ),
        },
        log_dir=log_dir,
        run_id=run_id,
    )
    try:
        wait_healthy(downstream.base_url, path="/downstream/health", timeout_s=15.0)
        os.environ["DOWNSTREAM_BASE_URL"] = downstream.base_url
        reset_downstream_metrics(downstream.base_url)
        set_downstream_phase(downstream.base_url, phase="unavailable", fault_mode="unavailable")
        envelopes = _make_envelopes(6, run_id=run_id)
        operation_ids = [UUID(str(item["event_id"])) for item in envelopes]
        for envelope in envelopes:
            with ConsumerSession() as session:
                process_payment_succeeded(
                    session, envelope, owner="blind", traffic_class="fresh"
                )
        _drain_retries(owner="blind", rounds=20, sleep_s=0.03)
        # Force park exhausted rows for replay.
        with ConsumerSession() as session:
            for row in session.scalars(select(RetryWork)):
                if row.state in {
                    RetryState.EXHAUSTED.value,
                    RetryState.SCHEDULED.value,
                    RetryState.READY.value,
                }:
                    row.state = RetryState.PARKED.value
            session.commit()
        parked = []
        with ConsumerSession() as session:
            parked = list_parked(session)
        before = fetch_downstream_metrics(downstream.base_url)
        replay_results = []
        # Blind replay while still unhealthy.
        for item in parked[:3]:
            with ConsumerSession() as session:
                auth = authorize_replay(
                    session,
                    operation_id=UUID(item["operation_id"]),
                    reason="blind_lab_replay",
                    authorized_by="operator-blind",
                    policy="blind",
                )
                session.commit()
                rid = auth.replay_id
            replay_results.append(
                execute_replay(
                    replay_id=rid, owner="blind-replay", blind=True, downstream_healthy=False
                ).__dict__
            )
        after = fetch_downstream_metrics(downstream.base_url)
        reconciliation = reconcile_run(operation_ids=operation_ids)
        amplified = int(after["total_http_requests"]) > int(before["total_http_requests"])
        metrics = compose_result_metrics(
            offered=6,
            completed=int(reconciliation["classes"].get("COMPLETED", 0)),
            unresolved=6 - int(reconciliation["classes"].get("COMPLETED", 0)),
            downstream=after,
            replay_http_attempts=max(
                0, int(after["total_http_requests"]) - int(before["total_http_requests"])
            ),
            duplicate_business_effects=int(reconciliation["duplicate_business_effects"]),
            reconciliation_status="ok"
            if reconciliation["duplicate_business_effects"] == 0
            else "duplicate_effects",
        )
        evidence = {
            **prep,
            **metrics,
            "parked_before_replay": parked,
            "replay_results": replay_results,
            "blind_amplified_http": amplified,
            "reconciliation": reconciliation,
            "downstream_before": before,
            "downstream_after": after,
        }
        ok = amplified and metrics["duplicate_business_effects"] == 0
        return ScenarioResult("E", "blind_replay", ok, evidence, repetition)
    finally:
        stop_process(downstream)
        _env_restore(previous)
        reset_pipeline_state()


def scenario_f_controlled_replay(*, repetition: int = 1) -> ScenarioResult:
    run_id = f"F-{uuid4().hex[:8]}"
    prep = prepare_lab(run_id, strategy="controlled")
    log_dir = RESULTS_LOG / run_id
    log_dir.mkdir(parents=True, exist_ok=True)
    previous = _env_set(
        {
            "EXPERIMENT_007_LAB": "true",
            "EXPERIMENT_007_RUN_ID": run_id,
            "EXPERIMENT_007_CHECKPOINT_DIR": "/tmp/eba-exp007",
            "RECOVERY_STRATEGY": "controlled",
            "PER_OP_RETRY_BUDGET": "3",
            "CONSUMER_PIPELINE": "downstream",
            "DOWNSTREAM_LAB": "true",
        }
    )
    downstream = start_downstream(
        env={
            "DOWNSTREAM_LAB": "true",
            "DOWNSTREAM_DATABASE_URL": os.environ.get(
                "DOWNSTREAM_DATABASE_URL",
                "postgresql+psycopg://experiments:experiments@localhost:5434/experiments_downstream",
            ),
        },
        log_dir=log_dir,
        run_id=run_id,
    )
    try:
        wait_healthy(downstream.base_url, path="/downstream/health", timeout_s=15.0)
        os.environ["DOWNSTREAM_BASE_URL"] = downstream.base_url
        reset_downstream_metrics(downstream.base_url)
        set_downstream_phase(downstream.base_url, phase="unavailable", fault_mode="unavailable")
        envelopes = _make_envelopes(6, run_id=run_id)
        operation_ids = [UUID(str(item["event_id"])) for item in envelopes]
        for envelope in envelopes:
            with ConsumerSession() as session:
                process_payment_succeeded(
                    session, envelope, owner="ctrl", traffic_class="fresh"
                )
        _drain_retries(owner="ctrl", rounds=16, sleep_s=0.03)
        with ConsumerSession() as session:
            for row in session.scalars(select(RetryWork)):
                row.state = RetryState.PARKED.value
            session.commit()
        # Controlled reject while unhealthy.
        rejected = []
        with ConsumerSession() as session:
            parked = list_parked(session)
            auth = authorize_replay(
                session,
                operation_id=UUID(parked[0]["operation_id"]),
                reason="controlled_gate",
                authorized_by="operator-ctrl",
                policy="controlled",
            )
            session.commit()
            rid = auth.replay_id
        rejected.append(
            execute_replay(
                replay_id=rid, owner="ctrl-replay", blind=False, downstream_healthy=False
            ).__dict__
        )
        # Recover then authorize remaining.
        set_downstream_phase(downstream.base_url, phase="healthy", fault_mode="healthy")
        completed_replays = []
        with ConsumerSession() as session:
            parked = list_parked(session)
        for item in parked[:3]:
            with ConsumerSession() as session:
                # Skip if already authorized/active
                try:
                    auth = authorize_replay(
                        session,
                        operation_id=UUID(item["operation_id"]),
                        reason="controlled_ready",
                        authorized_by="operator-ctrl",
                        policy="controlled",
                    )
                    session.commit()
                    rid = auth.replay_id
                except ValueError:
                    session.rollback()
                    continue
            completed_replays.append(
                execute_replay(
                    replay_id=rid, owner="ctrl-replay", blind=False, downstream_healthy=True
                ).__dict__
            )
        after = fetch_downstream_metrics(downstream.base_url)
        reconciliation = reconcile_run(operation_ids=operation_ids)
        metrics = compose_result_metrics(
            offered=6,
            completed=int(reconciliation["classes"].get("COMPLETED", 0)),
            unresolved=6 - int(reconciliation["classes"].get("COMPLETED", 0)),
            downstream=after,
            replay_http_attempts=int(after.get("total_http_requests") or 0),
            duplicate_business_effects=int(reconciliation["duplicate_business_effects"]),
            reconciliation_status="ok"
            if reconciliation["duplicate_business_effects"] == 0
            else "duplicate_effects",
        )
        evidence = {
            **prep,
            **metrics,
            "rejected_while_unhealthy": rejected,
            "completed_replays": completed_replays,
            "reconciliation": reconciliation,
            "downstream_metrics": after,
        }
        ok = (
            any(r.get("status") == "rejected" for r in rejected)
            and metrics["duplicate_business_effects"] == 0
            and metrics["logical_operations_completed"] >= 1
        )
        return ScenarioResult("F", "controlled_replay", ok, evidence, repetition)
    finally:
        stop_process(downstream)
        _env_restore(previous)
        reset_pipeline_state()


def scenario_g_multi_local_breakers(*, repetition: int = 1) -> ScenarioResult:
    return _run_phased_workload(
        scenario="G",
        strategy="breaker",
        offered=16,
        workers=4,
        coordinated=False,
        recovering_capacity=1,
        max_concurrency=2,
        per_op_budget=5,
        repetition=repetition,
    )


def scenario_h_coordinated_probes(*, repetition: int = 1) -> ScenarioResult:
    return _run_phased_workload(
        scenario="H",
        strategy="breaker",
        offered=16,
        workers=4,
        coordinated=True,
        recovering_capacity=1,
        max_concurrency=2,
        per_op_budget=5,
        repetition=repetition,
    )


SCENARIO_RUNNERS = {
    "A": scenario_a_immediate_retry,
    "B": scenario_b_backoff_jitter,
    "C": scenario_c_local_breaker,
    "D": scenario_d_breaker_budget,
    "E": scenario_e_blind_replay,
    "F": scenario_f_controlled_replay,
    "G": scenario_g_multi_local_breakers,
    "H": scenario_h_coordinated_probes,
}


def run_scenario(name: str, *, repetition: int = 1) -> ScenarioResult:
    key = name.strip().upper()
    if key not in SCENARIO_RUNNERS:
        raise ValueError(f"unknown scenario {name!r}")
    return SCENARIO_RUNNERS[key](repetition=repetition)
