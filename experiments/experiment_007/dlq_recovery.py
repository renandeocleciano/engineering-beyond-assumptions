"""Physical RabbitMQ DLQ inspection and controlled republication (Exp007 corrected)."""

from __future__ import annotations

import asyncio
import json
from typing import Any
from uuid import UUID

import aio_pika
from aio_pika import DeliveryMode, Message

from app.outbox.publisher import publish_sync
from app.outbox.topology import DLQ_NAME, EXCHANGE_NAME, ROUTING_KEY_PAYMENT_SUCCEEDED
from consumer.db import SessionLocal
from experiments.experiment_007.recovery.controller import authorize_replay


async def peek_dlq_messages(rabbitmq_url: str, *, limit: int = 20) -> list[dict[str, Any]]:
    connection = await aio_pika.connect_robust(rabbitmq_url)
    out: list[dict[str, Any]] = []
    try:
        channel = await connection.channel()
        queue = await channel.declare_queue(DLQ_NAME, durable=True, passive=True)
        for _ in range(limit):
            message = await queue.get(fail=False, no_ack=False)
            if message is None:
                break
            try:
                body = json.loads(message.body.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError):
                body = {"raw": message.body.decode("utf-8", errors="replace")}
            out.append(
                {
                    "message_id": message.message_id,
                    "redelivered": bool(message.redelivered),
                    "body": body,
                    "delivery_tag": str(message.delivery_tag),
                }
            )
            # Requeue so the message remains inspectable for the next recovery step.
            await message.nack(requeue=True)
    finally:
        await connection.close()
    return out


def peek_dlq_messages_sync(rabbitmq_url: str, *, limit: int = 20) -> list[dict[str, Any]]:
    return asyncio.run(peek_dlq_messages(rabbitmq_url, limit=limit))


async def controlled_replay_from_dlq(
    rabbitmq_url: str,
    *,
    operation_id: UUID,
    authorized_by: str,
    reason: str,
    max_messages: int = 50,
) -> dict[str, Any]:
    """Authorize replay durably, then republish original envelope from DLQ to main exchange.

    ACK the DLQ message only after durable authorization + successful publish.
    """
    with SessionLocal() as session:
        auth = authorize_replay(
            session,
            operation_id=operation_id,
            reason=reason,
            authorized_by=authorized_by,
            policy="controlled",
        )
        session.commit()
        replay_id = auth.replay_id
        event_id = auth.event_id

    connection = await aio_pika.connect_robust(rabbitmq_url)
    try:
        channel = await connection.channel(publisher_confirms=True)
        exchange = await channel.declare_exchange(
            EXCHANGE_NAME, aio_pika.ExchangeType.TOPIC, durable=True
        )
        queue = await channel.declare_queue(DLQ_NAME, durable=True, passive=True)
        found = False
        for _ in range(max_messages):
            message = await queue.get(fail=False, no_ack=False)
            if message is None:
                break
            try:
                body = json.loads(message.body.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError):
                await message.nack(requeue=True)
                continue
            msg_event = str(body.get("event_id") or "")
            if msg_event != str(event_id) and str(message.message_id) != str(event_id):
                await message.nack(requeue=True)
                continue
            # Preserve original event/operation identity.
            body["event_id"] = str(event_id)
            if isinstance(body.get("payload"), dict):
                # operation_id == event_id in this lab pipeline
                pass
            pub = Message(
                json.dumps(body, separators=(",", ":"), sort_keys=True).encode("utf-8"),
                delivery_mode=DeliveryMode.PERSISTENT,
                content_type="application/json",
                message_id=str(event_id),
                headers={
                    **dict(message.headers or {}),
                    "event_id": str(event_id),
                    "replay_id": str(replay_id),
                    "x-eba-replay": "controlled",
                },
            )
            await exchange.publish(pub, routing_key=ROUTING_KEY_PAYMENT_SUCCEEDED, mandatory=True)
            await message.ack()
            found = True
            with SessionLocal() as session:
                from sqlalchemy import select

                from consumer.retry_models import ReplayAuthorization

                row = session.scalar(
                    select(ReplayAuthorization).where(ReplayAuthorization.replay_id == replay_id)
                )
                if row is not None:
                    row.status = "dispatched"
                    row.result = "republished_from_dlq"
                    session.commit()
            break
        return {
            "found": found,
            "replay_id": str(replay_id),
            "event_id": str(event_id),
            "operation_id": str(operation_id),
        }
    finally:
        await connection.close()


def controlled_replay_from_dlq_sync(
    rabbitmq_url: str,
    *,
    operation_id: UUID,
    authorized_by: str,
    reason: str,
) -> dict[str, Any]:
    return asyncio.run(
        controlled_replay_from_dlq(
            rabbitmq_url,
            operation_id=operation_id,
            authorized_by=authorized_by,
            reason=reason,
        )
    )


def blind_republish_from_dlq_sync(rabbitmq_url: str, *, event_id: str) -> dict[str, Any]:
    """Unsafe baseline: republish without readiness checks (still ACK only after publish)."""
    messages = peek_dlq_messages_sync(rabbitmq_url, limit=50)
    target = None
    for item in messages:
        body = item.get("body") or {}
        if str(body.get("event_id")) == event_id or str(item.get("message_id")) == event_id:
            target = body
            break
    if target is None:
        return {"found": False, "published": False}
    result = publish_sync(target, event_id=event_id)
    # Consume matching DLQ message after publish.
    return asyncio.run(
        _ack_matching_dlq(rabbitmq_url, event_id=event_id, published=result.accepted)
    )


async def _ack_matching_dlq(
    rabbitmq_url: str, *, event_id: str, published: bool
) -> dict[str, Any]:
    connection = await aio_pika.connect_robust(rabbitmq_url)
    try:
        channel = await connection.channel()
        queue = await channel.declare_queue(DLQ_NAME, durable=True, passive=True)
        for _ in range(50):
            message = await queue.get(fail=False, no_ack=False)
            if message is None:
                break
            try:
                body = json.loads(message.body.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError):
                await message.nack(requeue=True)
                continue
            if str(body.get("event_id")) == event_id or str(message.message_id) == event_id:
                if published:
                    await message.ack()
                else:
                    await message.nack(requeue=True)
                return {"found": True, "published": published, "event_id": event_id}
            await message.nack(requeue=True)
        return {"found": False, "published": published, "event_id": event_id}
    finally:
        await connection.close()
