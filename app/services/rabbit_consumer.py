"""RabbitMQ consumer for job log messages (port of ``RabbitMqConfig`` + the ``@RabbitListener``)."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable

import aio_pika
from aio_pika.abc import AbstractIncomingMessage, AbstractRobustConnection
from pydantic import ValidationError

from app.core.config import Settings
from app.schemas.log import GelfLogEntry

logger = logging.getLogger(__name__)

LogHandler = Callable[[GelfLogEntry, "str | None"], Awaitable[None]]

PREFETCH = 250  # Spring AMQP's default
RECONNECT_DELAY_SECONDS = 5.0


class RabbitLogConsumer:
    """Declares the exchange/queues and feeds every message to ``handler``, one at a time and in order.

    Like Spring's listener container it keeps trying to connect in the background, so the
    application starts (and serves requests) even while RabbitMQ is unavailable.
    """

    def __init__(self, settings: Settings, handler: LogHandler) -> None:
        self._settings = settings
        self._handler = handler
        self._task: asyncio.Task[None] | None = None
        self._connection: AbstractRobustConnection | None = None

    def start(self) -> None:
        self._task = asyncio.create_task(self._run(), name="rabbit-log-consumer")

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
            self._task = None
        if self._connection is not None:
            await self._connection.close()
            self._connection = None

    async def _run(self) -> None:
        while True:
            try:
                await self._consume()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                # a broker that is down or restarting is an expected, self-healing condition
                logger.warning("RabbitMQ consumer stopped (%s); reconnecting in %.0fs", exc, RECONNECT_DELAY_SECONDS)
                await asyncio.sleep(RECONNECT_DELAY_SECONDS)

    async def _consume(self) -> None:
        s = self._settings
        self._connection = await aio_pika.connect_robust(
            host=s.rabbitmq_host, port=s.rabbitmq_port, login=s.rabbitmq_username, password=s.rabbitmq_password
        )
        channel = await self._connection.channel()
        await channel.set_qos(prefetch_count=PREFETCH)

        exchange = await channel.declare_exchange(
            s.rabbit_exchange, aio_pika.ExchangeType.TOPIC, durable=True, auto_delete=False
        )
        logs_queue = await channel.declare_queue(s.rabbit_queue, durable=True)
        await logs_queue.bind(exchange, routing_key=s.rabbit_routing_key)
        # Declared for parity with the Spring app; nothing consumes it there either.
        finished_queue = await channel.declare_queue(s.rabbit_finished_queue, durable=True)
        await finished_queue.bind(exchange, routing_key=s.rabbit_finished_routing_key)

        logger.info("Consuming job logs from queue '%s' (bound to '%s')", s.rabbit_queue, s.rabbit_routing_key)
        async with logs_queue.iterator() as messages:
            async for message in messages:
                await self._process(message)

    async def _process(self, message: AbstractIncomingMessage) -> None:
        try:
            entry = GelfLogEntry.model_validate_json(message.body)
        except ValidationError as exc:
            # Unparseable payloads can never succeed: drop instead of redelivering forever.
            # (log the reason only - the payload itself may be large or sensitive)
            reasons = [f"{err['type']}: {err['msg']}" for err in exc.errors()[:3]]
            logger.warning("Dropping malformed log message (routing key %s): %s", message.routing_key, reasons)
            await message.reject(requeue=False)
            return

        try:
            await self._handler(entry, message.routing_key)
        except Exception:
            logger.exception("Failed to handle log message (routing key %s)", message.routing_key)
            # One retry for transient problems (e.g. database hiccup); then give up so it cannot loop forever.
            await message.nack(requeue=not message.redelivered)
            return
        await message.ack()
