"""RabbitMQ topology for Experiment 006.

Single-node classic durable queues. This does not prove clustered HA.
"""

from __future__ import annotations

import asyncio
from typing import Any

import aio_pika
from aio_pika import ExchangeType

from app.outbox.topology import (
    DLQ_NAME,
    DLX_EXCHANGE_NAME,
    EXCHANGE_NAME,
    QUEUE_NAME,
    QUEUE_TYPE,
    ROUTING_KEY_DLQ,
    ROUTING_KEY_PAYMENT_SUCCEEDED,
)

QUEUE_DURABLE = True
MESSAGE_PERSISTENT = True

__all__ = [
    "DLQ_NAME",
    "DLX_EXCHANGE_NAME",
    "EXCHANGE_NAME",
    "MESSAGE_PERSISTENT",
    "QUEUE_DURABLE",
    "QUEUE_NAME",
    "QUEUE_TYPE",
    "ROUTING_KEY_DLQ",
    "ROUTING_KEY_PAYMENT_SUCCEEDED",
    "declare_topology",
    "declare_topology_sync",
    "purge_lab_queues",
    "purge_lab_queues_sync",
    "queue_message_count",
    "queue_message_count_sync",
]


async def declare_topology(rabbitmq_url: str) -> dict[str, Any]:
    connection = await aio_pika.connect_robust(rabbitmq_url)
    try:
        channel = await connection.channel()
        exchange = await channel.declare_exchange(
            EXCHANGE_NAME, ExchangeType.TOPIC, durable=True
        )
        dlx = await channel.declare_exchange(
            DLX_EXCHANGE_NAME, ExchangeType.TOPIC, durable=True
        )
        dlq = await channel.declare_queue(
            DLQ_NAME,
            durable=True,
            arguments={"x-queue-type": QUEUE_TYPE},
        )
        await dlq.bind(dlx, routing_key=ROUTING_KEY_DLQ)

        queue = await channel.declare_queue(
            QUEUE_NAME,
            durable=True,
            arguments={
                "x-queue-type": QUEUE_TYPE,
                "x-dead-letter-exchange": DLX_EXCHANGE_NAME,
                "x-dead-letter-routing-key": ROUTING_KEY_DLQ,
            },
        )
        await queue.bind(exchange, routing_key=ROUTING_KEY_PAYMENT_SUCCEEDED)
        return {
            "exchange": EXCHANGE_NAME,
            "dlx": DLX_EXCHANGE_NAME,
            "queue": QUEUE_NAME,
            "dlq": DLQ_NAME,
            "routing_key": ROUTING_KEY_PAYMENT_SUCCEEDED,
            "queue_type": QUEUE_TYPE,
            "durable": QUEUE_DURABLE,
            "persistent_messages": MESSAGE_PERSISTENT,
            "publisher_confirms": True,
            "mandatory_publish": True,
            "manual_acks": True,
            "ha_claim": (
                "single-node classic queue; not production-grade replicated durability"
            ),
        }
    finally:
        await connection.close()


def declare_topology_sync(rabbitmq_url: str) -> dict[str, Any]:
    return asyncio.run(declare_topology(rabbitmq_url))


async def queue_message_count(rabbitmq_url: str, queue_name: str = QUEUE_NAME) -> int:
    connection = await aio_pika.connect_robust(rabbitmq_url)
    try:
        channel = await connection.channel()
        queue = await channel.declare_queue(
            queue_name,
            durable=True,
            passive=True,
        )
        return int(queue.declaration_result.message_count or 0)
    finally:
        await connection.close()


def queue_message_count_sync(rabbitmq_url: str, queue_name: str = QUEUE_NAME) -> int:
    return asyncio.run(queue_message_count(rabbitmq_url, queue_name))


async def purge_lab_queues(rabbitmq_url: str) -> None:
    connection = await aio_pika.connect_robust(rabbitmq_url)
    try:
        channel = await connection.channel()
        for name in (QUEUE_NAME, DLQ_NAME):
            try:
                queue = await channel.declare_queue(name, durable=True, passive=True)
                await queue.purge()
            except Exception:  # noqa: BLE001 — queue may not exist yet
                continue
    finally:
        await connection.close()


def purge_lab_queues_sync(rabbitmq_url: str) -> None:
    asyncio.run(purge_lab_queues(rabbitmq_url))
