"""RabbitMQ consumer worker with manual acknowledgements."""

from __future__ import annotations

import asyncio
import json
import logging
import signal
from typing import Any
from uuid import UUID

import aio_pika
from aio_pika.abc import AbstractChannel, AbstractIncomingMessage

from app.outbox.topology import DLQ_NAME, QUEUE_NAME
from consumer.db import SessionLocal
from consumer.models import ConsumerDeliveryMetric
from consumer.pipeline import process_payment_succeeded
from consumer.service import handle_delivery
from consumer.settings import ConsumerSettings
from experiments.experiment_006.topology import declare_topology

logger = logging.getLogger(__name__)
_stopping = False


def _install_signal_handlers() -> None:
    def _stop(*_args: object) -> None:
        global _stopping
        _stopping = True

    signal.signal(signal.SIGINT, _stop)
    signal.signal(signal.SIGTERM, _stop)


def _as_uuid(value: Any) -> UUID | None:
    if value is None:
        return None
    try:
        return UUID(str(value))
    except (ValueError, TypeError):
        return None


async def _on_message(
    message: AbstractIncomingMessage,
    *,
    channel: AbstractChannel,
    settings: ConsumerSettings,
) -> None:
    raw: Any
    try:
        raw = json.loads(message.body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        # Broker DLX via reject(requeue=False) — poison stays visible in DLQ.
        await message.reject(requeue=False)
        return

    event_id = None
    if isinstance(raw, dict) and raw.get("event_id"):
        event_id = str(raw["event_id"])

    outcome = "error"
    result_event_id: UUID | None = None
    with SessionLocal() as session:
        try:
            if settings.consumer_pipeline == "downstream":
                pipe = process_payment_succeeded(
                    session,
                    raw,
                    owner=settings.consumer_owner,
                    traffic_class="fresh",
                )
                outcome = pipe.outcome
                result_event_id = pipe.event_id
            else:
                handled = handle_delivery(
                    session,
                    raw,
                    owner=settings.consumer_owner,
                    mode=settings.consumer_mode,
                    hard_exit=True,
                )
                outcome = handled.outcome
                result_event_id = handled.event_id
            session.add(
                ConsumerDeliveryMetric(
                    event_id=result_event_id
                    or _as_uuid(raw.get("event_id") if isinstance(raw, dict) else None),
                    delivery_tag=str(message.delivery_tag),
                    redelivered=bool(message.redelivered),
                    outcome=outcome,
                )
            )
            session.commit()
        except Exception:
            session.rollback()
            logger.exception("consumer_handler_error event_id=%s", event_id)
            headers = dict(message.headers or {})
            raw_attempts = headers.get("x-eba-attempts", 0)
            try:
                attempts = int(str(raw_attempts)) + 1
            except (TypeError, ValueError):
                attempts = 1
            if attempts >= settings.consumer_max_delivery_attempts:
                await message.reject(requeue=False)
                return
            # Bounded retry: republish with attempt counter, then ACK original.
            try:
                exchange = await channel.declare_exchange(
                    "payments.events",
                    aio_pika.ExchangeType.TOPIC,
                    durable=True,
                )
                await exchange.publish(
                    aio_pika.Message(
                        message.body,
                        delivery_mode=aio_pika.DeliveryMode.PERSISTENT,
                        content_type="application/json",
                        headers={**headers, "x-eba-attempts": attempts},
                        message_id=message.message_id,
                    ),
                    routing_key="payment.succeeded",
                )
                await message.ack()
            except Exception:
                logger.exception("retry_republish_failed event_id=%s", event_id)
                await message.reject(requeue=False)
            return

        if outcome == "rejected":
            # Invalid / unsupported events become unresolved DLQ work.
            await message.reject(requeue=False)
            return

        await message.ack()


async def run_consumer() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    _install_signal_handlers()
    settings = ConsumerSettings()
    await declare_topology(settings.rabbitmq_url)
    connection = await aio_pika.connect_robust(settings.rabbitmq_url)
    channel = await connection.channel()
    await channel.set_qos(prefetch_count=settings.rabbitmq_prefetch)
    await channel.declare_queue(DLQ_NAME, durable=True, passive=True)
    queue = await channel.declare_queue(QUEUE_NAME, durable=True, passive=True)

    async with queue.iterator() as iterator:
        async for message in iterator:
            if _stopping:
                break
            # Manual ACK/NACK/DLQ only — do not use message.process() auto-ack.
            await _on_message(message, channel=channel, settings=settings)

    await connection.close()


def main() -> None:
    asyncio.run(run_consumer())


if __name__ == "__main__":
    main()
