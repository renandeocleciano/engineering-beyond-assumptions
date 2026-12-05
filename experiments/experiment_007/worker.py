"""Exp007 RabbitMQ consumer worker with durable retry scheduler loop."""

from __future__ import annotations

import asyncio
import json
import logging
import signal
from typing import Any

import aio_pika
from aio_pika.abc import AbstractIncomingMessage

from app.outbox.topology import DLQ_NAME, QUEUE_NAME
from consumer.db import SessionLocal
from consumer.pipeline import process_payment_succeeded
from consumer.retry_service import claim_due_retries
from consumer.settings import ConsumerSettings
from experiments.experiment_006.topology import declare_topology

logger = logging.getLogger(__name__)
_stopping = False


def _install_handlers() -> None:
    def _stop(*_a: object) -> None:
        global _stopping
        _stopping = True

    signal.signal(signal.SIGINT, _stop)
    signal.signal(signal.SIGTERM, _stop)


async def _handle_message(
    message: AbstractIncomingMessage, settings: ConsumerSettings
) -> None:
    try:
        raw: Any = json.loads(message.body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        await message.reject(requeue=False)
        return

    with SessionLocal() as session:
        result = process_payment_succeeded(
            session, raw, owner=settings.consumer_owner, traffic_class="fresh"
        )
    if result.outcome in {"rejected", "parked_dlq"}:
        # Physical DLX/DLQ via reject(requeue=False). parked_dlq already durably parked.
        await message.reject(requeue=False)
        return
    # scheduled / completed / parked / unknown / breaker_rejected all ACK —
    # durable retry_work (or completion) is the recovery source of truth.
    await message.ack()


def _process_due_retries(settings: ConsumerSettings) -> int:
    processed = 0
    envelopes: list[dict[str, Any]] = []
    with SessionLocal() as session:
        rows = claim_due_retries(session, owner=settings.consumer_owner, limit=10)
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
    for envelope in envelopes:
        with SessionLocal() as session:
            process_payment_succeeded(
                session,
                envelope,
                owner=settings.consumer_owner,
                traffic_class="retry",
            )
        processed += 1
    return processed


async def run_worker() -> None:
    global _stopping
    _stopping = False
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    _install_handlers()
    settings = ConsumerSettings()
    await declare_topology(settings.rabbitmq_url)
    connection = await aio_pika.connect_robust(settings.rabbitmq_url)
    channel = await connection.channel()
    await channel.set_qos(prefetch_count=settings.rabbitmq_prefetch)
    await channel.declare_queue(DLQ_NAME, durable=True, passive=True)
    queue = await channel.declare_queue(QUEUE_NAME, durable=True, passive=True)

    async def _retry_loop() -> None:
        while not _stopping:
            try:
                _process_due_retries(settings)
            except Exception:  # noqa: BLE001
                logger.exception("retry_loop_error")
            await asyncio.sleep(0.05)

    retry_task = asyncio.create_task(_retry_loop())
    try:
        async with queue.iterator() as iterator:
            async for message in iterator:
                if _stopping:
                    break
                await _handle_message(message, settings)
    finally:
        _stopping = True
        retry_task.cancel()
        await connection.close()


def main() -> None:
    asyncio.run(run_worker())


if __name__ == "__main__":
    main()
