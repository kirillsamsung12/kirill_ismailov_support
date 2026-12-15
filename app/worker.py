"""Фоновый обработчик событий очереди RabbitMQ (Вариант 2, kirill_ismailov)."""
import asyncio
import json
import logging
import os

import aio_pika
from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker

from .notifications import process_ticket_created
from .queue import AMQP_URL, QUEUE_NAME

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [kirill_ismailov_worker] %(levelname)s: %(message)s",
)
log = logging.getLogger("worker")

DATABASE_URL = os.environ.get(
    "DATABASE_URL",
    "postgresql+asyncpg://app:changeme@db:5432/kirill_ismailov",
)
engine = create_async_engine(DATABASE_URL, pool_size=5, max_overflow=5)
SessionLocal = async_sessionmaker(engine, expire_on_commit=False)


async def handle_message(message: aio_pika.abc.AbstractIncomingMessage) -> None:
    async with message.process(requeue=True):
        payload = json.loads(message.body.decode("utf-8"))
        ticket_id = int(payload["ticket_id"])
        event_key = str(payload.get("event_key") or f"ticket_created:{ticket_id}")
        async with SessionLocal() as session:
            created = await process_ticket_created(
                session,
                ticket_id=ticket_id,
                event_key=event_key,
                delivery_mode="queue",
            )
        if created:
            log.info("Processed event %s -> notification saved & summary refreshed (ticket #%d)", event_key, ticket_id)
        else:
            log.info("Duplicate event %s ignored idempotently (ticket #%d)", event_key, ticket_id)


async def main() -> None:
    log.info("Connecting to broker %s, queue %s", AMQP_URL, QUEUE_NAME)
    for attempt in range(1, 31):
        try:
            conn = await aio_pika.connect_robust(AMQP_URL)
            break
        except Exception as exc:
            log.warning("Broker connect attempt %d/30 failed: %s", attempt, exc)
            await asyncio.sleep(2)
    else:
        raise RuntimeError("Could not connect to RabbitMQ broker")

    async with conn:
        channel = await conn.channel()
        await channel.set_qos(prefetch_count=10)
        queue = await channel.declare_queue(QUEUE_NAME, durable=True)
        log.info("Worker ready, listening on queue %s", QUEUE_NAME)
        await queue.consume(handle_message)
        await asyncio.Future()


if __name__ == "__main__":
    asyncio.run(main())
