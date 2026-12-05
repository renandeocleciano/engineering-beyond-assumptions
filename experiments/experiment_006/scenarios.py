"""Scenario A–I implementations for Experiment 006."""

from __future__ import annotations

import time
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

from sqlalchemy import select

from app.config import Settings
from app.db import SessionLocal, engine
from app.laboratory import reset_experiment_006_state
from app.outbox.events import stable_payment_succeeded_event_id
from app.outbox.faults import checkpoint_dir
from app.outbox.models import OutboxEvent, OutboxPublishAttempt, OutboxStatus
from app.outbox.publisher import OutboxPublisher, publish_sync
from app.outbox.service import event_envelope
from app.payments.models import PaymentOperation
from app.payments.service import execute_payment
from app.payments.states import PaymentStatus
from consumer.bootstrap import main as bootstrap_consumer
from consumer.db import SessionLocal as ConsumerSessionLocal
from consumer.models import CurrencyTotal, FinancialProjection, ProcessedEvent
from consumer.service import handle_delivery
from experiments.experiment_006.lifecycle import (
    start_consumer,
    start_relay,
    stop_worker,
    wait_worker_exit,
)
from experiments.experiment_006.relay import run_relay_once
from experiments.experiment_006.topology import (
    DLQ_NAME,
    declare_topology_sync,
    purge_lab_queues_sync,
    queue_message_count_sync,
)
from provider.bootstrap import main as bootstrap_provider


@dataclass
class ScenarioResult:
    scenario: str
    strategy: str
    ok: bool
    evidence: dict[str, Any]
    repetition: int = 1


def _utcnow() -> str:
    return datetime.now(UTC).isoformat()


def _base_env(run_id: str, **overrides: str) -> dict[str, str]:
    settings = Settings()
    env = {
        "DATABASE_URL": settings.database_url,
        "PROVIDER_DATABASE_URL": settings.database_url.replace(
            "/experiments", "/experiments_provider"
        )
        if "experiments_provider" not in settings.database_url
        else settings.database_url,
        "CONSUMER_DATABASE_URL": settings.consumer_database_url,
        "RABBITMQ_URL": settings.rabbitmq_url,
        "EXPERIMENT_006_LAB": "true",
        "EXPERIMENT_006_RUN_ID": run_id,
        "EXPERIMENT_006_CHECKPOINT_DIR": "/tmp/eba-exp006",
        "PAYMENT_PUBLICATION_MODE": "outbox",
        "CONSUMER_MODE": "safe",
        "CONSUMER_PIPELINE": "projection_only",
    }
    # Prefer Settings provider URL if available via env default.
    from provider.settings import ProviderSettings

    env["PROVIDER_DATABASE_URL"] = ProviderSettings().provider_database_url
    env.update(overrides)
    return env


def prepare_lab(run_id: str) -> dict[str, Any]:
    settings = Settings()
    reset_experiment_006_state(engine)
    bootstrap_provider()
    bootstrap_consumer()
    topology = declare_topology_sync(settings.rabbitmq_url)
    try:
        purge_lab_queues_sync(settings.rabbitmq_url)
    except Exception as exc:  # noqa: BLE001
        topology["purge_error"] = str(exc)
    return {"run_id": run_id, "topology": topology, "prepared_at": _utcnow()}


def _wait_until(predicate: Any, *, timeout_s: float = 15.0, interval_s: float = 0.1) -> bool:
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        if predicate():
            return True
        time.sleep(interval_s)
    return False


def scenario_a_direct_publish_crash(*, repetition: int = 1) -> ScenarioResult:
    """Crash after payment commit before direct publish → lost event.

    In-process cells use the exception barrier (not ``os._exit``) so pytest
    survives. Process-level hard exits are exercised in scenarios C/F via
    managed workers.
    """
    import os

    run_id = f"A-{uuid4().hex[:8]}"
    prep = prepare_lab(run_id)
    settings = Settings()
    os.environ["EXPERIMENT_006_LAB"] = "true"
    os.environ["PAYMENT_PUBLICATION_MODE"] = "direct"
    os.environ["EXPERIMENT_006_RUN_ID"] = run_id
    crashed = False
    payment_id = None
    try:
        execute_payment(
            idempotency_key=f"exp006-a-{run_id}",
            amount_minor=1000,
            currency="USD",
            recovery_strategy="conservative",
            crash_after="AFTER_PAYMENT_COMMIT_BEFORE_DIRECT_PUBLISH",
        )
    except RuntimeError as exc:
        crashed = "AFTER_PAYMENT_COMMIT_BEFORE_DIRECT_PUBLISH" in str(exc)
    finally:
        os.environ["PAYMENT_PUBLICATION_MODE"] = "outbox"

    with SessionLocal() as session:
        row = session.scalar(
            select(PaymentOperation).where(
                PaymentOperation.idempotency_key == f"exp006-a-{run_id}"
            )
        )
        assert row is not None
        payment_id = row.id
        status = row.status
        outbox = session.scalar(
            select(OutboxEvent).where(OutboxEvent.aggregate_id == payment_id)
        )
    with ConsumerSessionLocal() as csession:
        projections = list(
            csession.scalars(
                select(FinancialProjection).where(FinancialProjection.payment_id == payment_id)
            )
        )
    qdepth = queue_message_count_sync(settings.rabbitmq_url)
    evidence = {
        **prep,
        "payment_id": str(payment_id),
        "payment_status": status,
        "crash_after_commit": crashed,
        "outbox_row": None if outbox is None else outbox.status,
        "queue_depth": qdepth,
        "projections": len(projections),
        "lost_event": bool(
            crashed
            and status == PaymentStatus.SUCCEEDED.value
            and qdepth == 0
            and not projections
        ),
    }
    ok = bool(
        evidence["lost_event"]
        and evidence["outbox_row"] is None
        and evidence["payment_status"] == PaymentStatus.SUCCEEDED.value
    )
    return ScenarioResult("A", "direct_publish", ok, evidence, repetition)


def scenario_b_outbox_survives_crash(*, repetition: int = 1) -> ScenarioResult:
    run_id = f"B-{uuid4().hex[:8]}"
    prep = prepare_lab(run_id)
    import os

    os.environ["PAYMENT_PUBLICATION_MODE"] = "outbox"
    os.environ["EXPERIMENT_006_LAB"] = "true"
    crashed = False
    try:
        execute_payment(
            idempotency_key=f"exp006-b-{run_id}",
            amount_minor=1500,
            currency="USD",
            recovery_strategy="conservative",
            crash_after="AFTER_OUTBOX_COMMIT",
        )
    except RuntimeError as exc:
        crashed = "AFTER_OUTBOX_COMMIT" in str(exc)

    with SessionLocal() as session:
        payment = session.scalar(
            select(PaymentOperation).where(
                PaymentOperation.idempotency_key == f"exp006-b-{run_id}"
            )
        )
        assert payment is not None
        outbox = session.scalar(
            select(OutboxEvent).where(OutboxEvent.aggregate_id == payment.id)
        )
        evidence = {
            **prep,
            "crash_after_outbox_commit": crashed,
            "payment_status": payment.status,
            "outbox_status": None if outbox is None else outbox.status,
            "outbox_event_id": None if outbox is None else str(outbox.id),
            "durable_pending": bool(
                crashed
                and payment.status == PaymentStatus.SUCCEEDED.value
                and outbox is not None
                and outbox.status == OutboxStatus.PENDING.value
            ),
        }
        ok = evidence["durable_pending"]
    return ScenarioResult("B", "transactional_outbox", ok, evidence, repetition)


def scenario_c_relay_crash_duplicate_publish(*, repetition: int = 1) -> ScenarioResult:
    run_id = f"C-{uuid4().hex[:8]}"
    prep = prepare_lab(run_id)
    import os

    os.environ["PAYMENT_PUBLICATION_MODE"] = "outbox"
    os.environ["EXPERIMENT_006_LAB"] = "true"
    os.environ["EXPERIMENT_006_RUN_ID"] = run_id
    outcome = execute_payment(
        idempotency_key=f"exp006-c-{run_id}",
        amount_minor=2000,
        currency="USD",
        recovery_strategy="conservative",
    )
    event_id = str(stable_payment_succeeded_event_id(outcome.payment.id))
    log_dir = Path("experiments/experiment_006/results/pilot") / run_id
    env = _base_env(
        run_id,
        EXPERIMENT_006_CRASH_AFTER="AFTER_BROKER_CONFIRM_BEFORE_OUTBOX_UPDATE",
        EXPERIMENT_006_CRASH_EVENT_ID=event_id,
    )
    relay = start_relay(env=env, log_dir=log_dir, run_id=run_id, owner=f"r1-{run_id}")
    exit_code = wait_worker_exit(relay, timeout_s=20.0)
    checkpoint = checkpoint_dir(run_id) / "AFTER_BROKER_CONFIRM_BEFORE_OUTBOX_UPDATE.json"
    # Second relay recovers and publishes again.
    env2 = _base_env(run_id)
    env2.pop("EXPERIMENT_006_CRASH_AFTER", None)
    # Short lease so recovery is immediate if still claimed.
    with SessionLocal() as session:
        row = session.get(OutboxEvent, stable_payment_succeeded_event_id(outcome.payment.id))
        assert row is not None
        # Force claim expiry for recovery path.
        if row.status == OutboxStatus.CLAIMED.value:
            row.claim_expires_at = datetime.now(UTC)
            session.commit()
    published = run_relay_once(owner=f"r2-{run_id}")
    with SessionLocal() as session:
        row = session.get(OutboxEvent, stable_payment_succeeded_event_id(outcome.payment.id))
        attempts = list(
            session.scalars(
                select(OutboxPublishAttempt).where(
                    OutboxPublishAttempt.outbox_event_id
                    == stable_payment_succeeded_event_id(outcome.payment.id)
                )
            )
        )
        evidence = {
            **prep,
            "event_id": event_id,
            "relay1_exit_code": exit_code,
            "checkpoint_exists": checkpoint.exists(),
            "second_relay_published": published,
            "outbox_status": None if row is None else row.status,
            "publish_attempt_rows": len(attempts),
            "duplicate_publication_path": bool(
                checkpoint.exists()
                and len(attempts) >= 1
                and row is not None
                and row.status == OutboxStatus.PUBLISHED.value
            ),
        }
        # Queue may hold 1 or 2 messages depending on consumer absence.
        evidence["queue_depth"] = queue_message_count_sync(Settings().rabbitmq_url)
        ok = evidence["duplicate_publication_path"] and evidence["checkpoint_exists"]
    stop_worker(relay)
    return ScenarioResult("C", "outbox_relay", ok, evidence, repetition)


def scenario_d_unsafe_consumer_duplicate_effect(*, repetition: int = 1) -> ScenarioResult:
    run_id = f"D-{uuid4().hex[:8]}"
    prep = prepare_lab(run_id)
    import os

    os.environ["EXPERIMENT_006_LAB"] = "true"
    outcome = execute_payment(
        idempotency_key=f"exp006-d-{run_id}",
        amount_minor=1000,
        currency="USD",
        recovery_strategy="conservative",
    )
    run_relay_once(owner=f"relay-d-{run_id}")
    with SessionLocal() as session:
        outbox = session.scalar(
            select(OutboxEvent).where(OutboxEvent.aggregate_id == outcome.payment.id)
        )
        assert outbox is not None
        envelope = event_envelope(outbox)

    with ConsumerSessionLocal() as session:
        r1 = handle_delivery(session, envelope, owner="unsafe-1", mode="unsafe", hard_exit=False)
        r2 = handle_delivery(session, envelope, owner="unsafe-1", mode="unsafe", hard_exit=False)
        total = session.get(CurrencyTotal, "USD")
        evidence = {
            **prep,
            "first": r1.outcome,
            "second": r2.outcome,
            "currency_total": None if total is None else total.total_amount_minor,
            "update_count": None if total is None else total.update_count,
            "duplicate_effect": bool(total and total.total_amount_minor == 2000),
        }
        ok = evidence["duplicate_effect"] is True
    return ScenarioResult("D", "unsafe_consumer", ok, evidence, repetition)


def scenario_e_safe_consumer_one_effect(*, repetition: int = 1) -> ScenarioResult:
    run_id = f"E-{uuid4().hex[:8]}"
    prep = prepare_lab(run_id)
    outcome = execute_payment(
        idempotency_key=f"exp006-e-{run_id}",
        amount_minor=1000,
        currency="USD",
        recovery_strategy="conservative",
    )
    run_relay_once(owner=f"relay-e-{run_id}")
    with SessionLocal() as session:
        outbox = session.scalar(
            select(OutboxEvent).where(OutboxEvent.aggregate_id == outcome.payment.id)
        )
        assert outbox is not None
        envelope = event_envelope(outbox)
    with ConsumerSessionLocal() as session:
        r1 = handle_delivery(session, envelope, owner="safe-1", mode="safe", hard_exit=False)
        r2 = handle_delivery(session, envelope, owner="safe-2", mode="safe", hard_exit=False)
        projections = list(
            session.scalars(
                select(FinancialProjection).where(
                    FinancialProjection.payment_id == outcome.payment.id
                )
            )
        )
        total = session.get(CurrencyTotal, "USD")
        evidence = {
            **prep,
            "first": r1.outcome,
            "second": r2.outcome,
            "projections": len(projections),
            "currency_total": None if total is None else total.total_amount_minor,
            "one_effect": r1.outcome == "applied"
            and r2.outcome == "duplicate"
            and len(projections) == 1
            and (total is not None and total.total_amount_minor == 1000),
        }
        ok = evidence["one_effect"] is True
    return ScenarioResult("E", "idempotent_consumer", ok, evidence, repetition)


def scenario_f_consumer_crash_redelivery(*, repetition: int = 1) -> ScenarioResult:
    """Crash after consumer DB commit before ACK → broker redelivery, one effect."""
    run_id = f"F-{uuid4().hex[:8]}"
    prep = prepare_lab(run_id)
    outcome = execute_payment(
        idempotency_key=f"exp006-f-{run_id}",
        amount_minor=1000,
        currency="USD",
        recovery_strategy="conservative",
    )
    event_id = str(stable_payment_succeeded_event_id(outcome.payment.id))
    run_relay_once(owner=f"relay-f-{run_id}")
    log_dir = Path("experiments/experiment_006/results/pilot") / run_id
    env = _base_env(
        run_id,
        EXPERIMENT_006_CRASH_AFTER="AFTER_CONSUMER_DB_COMMIT_BEFORE_ACK",
        EXPERIMENT_006_CRASH_EVENT_ID=event_id,
        CONSUMER_MODE="safe",
    )
    consumer = start_consumer(env=env, log_dir=log_dir, run_id=run_id, owner=f"c1-{run_id}")
    exit_code = wait_worker_exit(consumer, timeout_s=25.0)
    checkpoint = checkpoint_dir(run_id) / "AFTER_CONSUMER_DB_COMMIT_BEFORE_ACK.json"
    # Confirm DB effect exists before restart.
    with ConsumerSessionLocal() as session:
        before = list(
            session.scalars(
                select(FinancialProjection).where(
                    FinancialProjection.payment_id == outcome.payment.id
                )
            )
        )
    # Restart without crash barrier — should ACK redelivery as duplicate.
    env2 = _base_env(run_id, CONSUMER_MODE="safe")
    consumer2 = start_consumer(
        env=env2, log_dir=log_dir, run_id=f"{run_id}-r", owner=f"c2-{run_id}"
    )
    drained = _wait_until(
        lambda: queue_message_count_sync(Settings().rabbitmq_url) == 0,
        timeout_s=20.0,
    )
    time.sleep(0.5)
    stop_worker(consumer2)
    with ConsumerSessionLocal() as session:
        after = list(
            session.scalars(
                select(FinancialProjection).where(
                    FinancialProjection.payment_id == outcome.payment.id
                )
            )
        )
        event_uuid = stable_payment_succeeded_event_id(outcome.payment.id)
        processed = session.get(ProcessedEvent, event_uuid)
        total = session.get(CurrencyTotal, "USD")
    evidence = {
        **prep,
        "event_id": event_id,
        "consumer1_exit": exit_code,
        "checkpoint_exists": checkpoint.exists(),
        "effect_before_restart": len(before),
        "effect_after_redelivery": len(after),
        "processed_present": processed is not None,
        "currency_total": None if total is None else total.total_amount_minor,
        "queue_drained": drained,
        "one_effect_after_redelivery": len(before) == 1
        and len(after) == 1
        and (total is not None and total.total_amount_minor == 1000)
        and checkpoint.exists(),
    }
    ok = evidence["one_effect_after_redelivery"] is True
    stop_worker(consumer)
    return ScenarioResult("F", "safe_consumer_redelivery", ok, evidence, repetition)


def scenario_g_multiple_relays(*, repetition: int = 1) -> ScenarioResult:
    run_id = f"G-{uuid4().hex[:8]}"
    prep = prepare_lab(run_id)
    ids = []
    for i in range(6):
        outcome = execute_payment(
            idempotency_key=f"exp006-g-{run_id}-{i}",
            amount_minor=500 + i,
            currency="USD",
            recovery_strategy="conservative",
        )
        ids.append(outcome.payment.id)
    log_dir = Path("experiments/experiment_006/results/pilot") / run_id
    env = _base_env(run_id)
    r1 = start_relay(env=env, log_dir=log_dir, run_id=run_id, owner=f"g1-{run_id}")
    r2 = start_relay(env=env, log_dir=log_dir, run_id=run_id, owner=f"g2-{run_id}")
    done = _wait_until(
        lambda: _all_published(ids),
        timeout_s=25.0,
    )
    stop_worker(r1)
    stop_worker(r2)
    with SessionLocal() as session:
        rows = list(
            session.scalars(select(OutboxEvent).where(OutboxEvent.aggregate_id.in_(ids)))
        )
        owners = {row.claim_owner for row in rows if row.status == OutboxStatus.CLAIMED.value}
        evidence = {
            **prep,
            "payment_count": len(ids),
            "published": sum(
                1 for row in rows if row.status == OutboxStatus.PUBLISHED.value
            ),
            "live_duplicate_claims": len(owners),
            "all_published": done
            and all(row.status == OutboxStatus.PUBLISHED.value for row in rows),
            "logical_event_count": len(rows),
        }
        ok = evidence["all_published"] and evidence["logical_event_count"] == len(ids)
    return ScenarioResult("G", "multiple_relays", ok, evidence, repetition)


def _all_published(payment_ids: list[Any]) -> bool:
    with SessionLocal() as session:
        rows = list(
            session.scalars(select(OutboxEvent).where(OutboxEvent.aggregate_id.in_(payment_ids)))
        )
        return len(rows) == len(payment_ids) and all(
            row.status == OutboxStatus.PUBLISHED.value for row in rows
        )


def scenario_h_broker_outage_backlog(*, repetition: int = 1) -> ScenarioResult:
    run_id = f"H-{uuid4().hex[:8]}"
    prep = prepare_lab(run_id)
    # Simulate broker outage by pointing relay at a closed port, then recover.
    import os

    os.environ["PAYMENT_PUBLICATION_MODE"] = "outbox"
    n = 20
    ids = []
    for i in range(n):
        outcome = execute_payment(
            idempotency_key=f"exp006-h-{run_id}-{i}",
            amount_minor=100,
            currency="USD",
            recovery_strategy="conservative",
        )
        ids.append(outcome.payment.id)
    with SessionLocal() as session:
        pending_before = session.scalar(
            select(OutboxEvent).where(OutboxEvent.status == OutboxStatus.PENDING.value)
        )
        pending_count = len(
            list(
                session.scalars(
                    select(OutboxEvent).where(
                        OutboxEvent.status.in_(
                            [OutboxStatus.PENDING.value, OutboxStatus.RETRY_PENDING.value]
                        )
                    )
                )
            )
        )
    # Attempt publish against bad URL (outage).
    bad = OutboxPublisher(rabbitmq_url="amqp://guest:guest@127.0.0.1:15999/")
    outage_error = None
    try:
        import asyncio

        async def _fail() -> None:
            await bad.connect()

        asyncio.run(_fail())
    except Exception as exc:  # noqa: BLE001
        outage_error = f"{type(exc).__name__}:{exc}"
    # Recovery with real broker.
    started = time.time()
    log_dir = Path("experiments/experiment_006/results/pilot") / run_id
    env = _base_env(run_id)
    relay = start_relay(env=env, log_dir=log_dir, run_id=run_id, owner=f"h-{run_id}")
    recovered = _wait_until(lambda: _all_published(ids), timeout_s=40.0)
    recovery_s = time.time() - started
    stop_worker(relay)
    evidence = {
        **prep,
        "events": n,
        "pending_before_recovery": pending_count,
        "outage_error": outage_error,
        "recovered": recovered,
        "recovery_seconds": round(recovery_s, 3),
        "pending_probe": pending_before is not None,
    }
    ok = recovered and pending_count == n and outage_error is not None
    return ScenarioResult("H", "broker_outage", ok, evidence, repetition)


def scenario_i_poison_message_dlq(*, repetition: int = 1) -> ScenarioResult:
    run_id = f"I-{uuid4().hex[:8]}"
    prep = prepare_lab(run_id)
    settings = Settings()
    # Publish an unsupported-version payload directly.
    bad_envelope = {
        "event_id": str(uuid4()),
        "event_type": "payment.succeeded",
        "event_version": 99,
        "aggregate_id": str(uuid4()),
        "aggregate_version": 1,
        "occurred_at": _utcnow(),
        "payload": {
            "payment_id": str(uuid4()),
            "merchant_reference": "poison",
            "amount_minor": 1,
            "currency": "USD",
        },
    }
    publish_sync(bad_envelope, event_id=str(bad_envelope["event_id"]))
    log_dir = Path("experiments/experiment_006/results/pilot") / run_id
    env = _base_env(run_id, CONSUMER_MODE="safe")
    consumer = start_consumer(env=env, log_dir=log_dir, run_id=run_id, owner=f"i-{run_id}")
    moved = _wait_until(
        lambda: queue_message_count_sync(settings.rabbitmq_url, DLQ_NAME) >= 1,
        timeout_s=20.0,
    )
    stop_worker(consumer)
    evidence = {
        **prep,
        "dlq_count": queue_message_count_sync(settings.rabbitmq_url, DLQ_NAME),
        "main_queue": queue_message_count_sync(settings.rabbitmq_url),
        "poison_routed_to_dlq": moved,
    }
    ok = evidence["poison_routed_to_dlq"] and evidence["dlq_count"] >= 1
    return ScenarioResult("I", "poison_dlq", ok, evidence, repetition)


SCENARIO_RUNNERS = {
    "A": scenario_a_direct_publish_crash,
    "B": scenario_b_outbox_survives_crash,
    "C": scenario_c_relay_crash_duplicate_publish,
    "D": scenario_d_unsafe_consumer_duplicate_effect,
    "E": scenario_e_safe_consumer_one_effect,
    "F": scenario_f_consumer_crash_redelivery,
    "G": scenario_g_multiple_relays,
    "H": scenario_h_broker_outage_backlog,
    "I": scenario_i_poison_message_dlq,
}


def run_scenario(name: str, *, repetition: int = 1) -> ScenarioResult:
    runner = SCENARIO_RUNNERS[name.upper()]
    return runner(repetition=repetition)
