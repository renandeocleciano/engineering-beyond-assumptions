"""RabbitMQ publisher with confirms and mandatory routing."""

from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass
from typing import Any
from uuid import UUID

import aio_pika
from aio_pika import DeliveryMode, Message
from aio_pika.abc import AbstractChannel, AbstractExchange, AbstractRobustConnection
from aio_pika.exceptions import DeliveryError

from app.config import Settings
from app.outbox.topology import EXCHANGE_NAME, ROUTING_KEY_PAYMENT_SUCCEEDED


@dataclass
class PublishResult:
    accepted: bool
    confirmed: bool
    routed: bool
    error: str | None = None


class OutboxPublisher:
    """Reusable aio-pika publisher. Confirms ≠ consumer completion."""

    def __init__(
        self,
        *,
        rabbitmq_url: str | None = None,
        exchange_name: str = EXCHANGE_NAME,
        routing_key: str = ROUTING_KEY_PAYMENT_SUCCEEDED,
    ) -> None:
        self.rabbitmq_url = rabbitmq_url or Settings().rabbitmq_url
        self.exchange_name = exchange_name
        self.routing_key = routing_key
        self._connection: AbstractRobustConnection | None = None
        self._channel: AbstractChannel | None = None
        self._exchange: AbstractExchange | None = None

    async def connect(self) -> None:
        self._connection = await aio_pika.connect_robust(self.rabbitmq_url)
        self._channel = await self._connection.channel(publisher_confirms=True)
        self._exchange = await self._channel.declare_exchange(
            self.exchange_name,
            aio_pika.ExchangeType.TOPIC,
            durable=True,
        )

    async def close(self) -> None:
        if self._connection is not None and not self._connection.is_closed:
            await self._connection.close()
        self._connection = None
        self._channel = None
        self._exchange = None

    async def publish(
        self,
        envelope: dict[str, Any],
        *,
        event_id: UUID | str,
    ) -> PublishResult:
        if self._exchange is None:
            await self.connect()
        assert self._exchange is not None
        body = json.dumps(envelope, separators=(",", ":"), sort_keys=True).encode("utf-8")
        message = Message(
            body,
            delivery_mode=DeliveryMode.PERSISTENT,
            content_type="application/json",
            message_id=str(event_id),
            type=str(envelope.get("event_type", "")),
            headers={"event_id": str(event_id)},
        )
        try:
            confirmation = await self._exchange.publish(
                message,
                routing_key=self.routing_key,
                mandatory=True,
            )
            # aio-pika/aiormq may return a Basic.Return DeliveredMessage for unroutable
            # mandatory publishes instead of raising DeliveryError.
            delivery = getattr(confirmation, "delivery", None)
            delivery_name = type(delivery).__name__ if delivery is not None else ""
            if delivery_name == "Return" or "Return" in repr(delivery):
                return PublishResult(
                    accepted=False,
                    confirmed=False,
                    routed=False,
                    error=f"unroutable:{delivery}",
                )
            return PublishResult(accepted=True, confirmed=True, routed=True, error=None)
        except DeliveryError as exc:
            return PublishResult(
                accepted=False,
                confirmed=False,
                routed=False,
                error=f"unroutable:{exc}",
            )
        except Exception as exc:  # noqa: BLE001 — broker/network classified for retry
            return PublishResult(
                accepted=False,
                confirmed=False,
                routed=False,
                error=f"{type(exc).__name__}:{exc}",
            )


def publish_sync(envelope: dict[str, Any], *, event_id: UUID | str) -> PublishResult:
    async def _run() -> PublishResult:
        publisher = OutboxPublisher()
        try:
            await publisher.connect()
            return await publisher.publish(envelope, event_id=event_id)
        finally:
            await publisher.close()

    return asyncio.run(_run())
