"""Fire-and-forget helpers (the equivalent of Spring's ``@Async``)."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Coroutine
from typing import Any

logger = logging.getLogger(__name__)

# Strong references: the event loop only keeps weak ones, so unreferenced tasks may be garbage collected.
_background: set[asyncio.Task[Any]] = set()


def spawn(coro: Coroutine[Any, Any, Any], *, name: str | None = None) -> asyncio.Task[Any]:
    """Run ``coro`` in the background; failures are logged instead of being silently dropped."""
    task = asyncio.create_task(coro, name=name)
    _background.add(task)
    task.add_done_callback(_finished)
    return task


def _finished(task: asyncio.Task[Any]) -> None:
    _background.discard(task)
    if task.cancelled():
        return
    exc = task.exception()
    if exc is not None:
        logger.error("Background task %s failed", task.get_name(), exc_info=exc)


async def wait_for_background_tasks() -> None:
    """Wait until every task started with :func:`spawn` has finished (used by tests and on shutdown)."""
    while _background:
        await asyncio.gather(*list(_background), return_exceptions=True)
