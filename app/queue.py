"""Клиент очереди сообщений RabbitMQ (Вариант 2, kirill_ismailov)."""
import asyncio
import json
import os
from typing import Optional

import aio_pika

AMQP_URL = os.environ.get("AMQP_URL", "amqp://guest:guest@broker:5672/")
QUEUE_NAME = os.environ.get("QUEUE_NAME", "kirill_ismailov.notifications")


class QueuePublisher:
    def __init__(self, url: str = AMQP_URL, queue_name: str = QUEUE_NAME):
        self.url = url
        self.queue_name = queue_name
        self._conn: Optional[aio_pika.abc.AbstractRobustConnection] = None
        self._channel: Optional[aio_pika.abc.AbstractChannel] = None
        self._lock = asyncio.Lock()

    async def ensure_connected(self) -> aio_pika.abc.AbstractChannel:
        async with self._lock:
            if self._conn is None or self._conn.is_closed:
                self._conn = await aio_pika.connect_robust(self.url)
                self._channel = await self._conn.channel()
                await self._channel.declare_queue(self.queue_name, durable=True)
            elif self._channel is None or self._channel.is_closed:
                self._channel = await self._conn.channel()
                await self._channel.declare_queue(self.queue_name, durable=True)
            return self._channel

    async def publish(self, payload: dict) -> None:
        channel = await self.ensure_connected()
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        msg = aio_pika.Message(
            body=body,
            content_type="application/json",
            delivery_mode=aio_pika.DeliveryMode.PERSISTENT,
            message_id=str(payload.get("event_key", "")),
        )
        await channel.default_exchange.publish(msg, routing_key=self.queue_name)

    async def close(self) -> None:
        async with self._lock:
            if self._channel and not self._channel.is_closed:
                await self._channel.close()
            if self._conn and not self._conn.is_closed:
                await self._conn.close()
            self._channel = None
            self._conn = None
