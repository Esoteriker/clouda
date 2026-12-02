"""Server-Sent Events stream of a job's logs (port of ``LogStreamServiceImpl``)."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator

from app.services.log_registry import CLOSE, DONE, JobLogRegistry, LogRecord


def parse_last_event_id(value: str | None) -> int:
    if value is None or not value.strip():
        return 0
    try:
        return int(value)
    except ValueError:
        return 0


def format_event(name: str, data: str, event_id: int | None = None) -> str:
    """Serialize one SSE event. ``data`` must be a single line (compact JSON always is)."""
    head = f"id:{event_id}\n" if event_id is not None else ""
    return f"{head}event:{name}\ndata:{data}\n\n"


def format_log(record: LogRecord) -> str:
    payload = json.dumps(record.to_payload(), ensure_ascii=False, separators=(",", ":"))
    return format_event("log", payload, record.seq)


DONE_EVENT = format_event("done", "true")


class LogStreamService:
    def __init__(self, registry: JobLogRegistry) -> None:
        self._registry = registry

    async def stream(self, job_id: str, last_event_id: str | None, timeout_seconds: float) -> AsyncIterator[str]:
        """Yield SSE frames: replay everything after ``last_event_id``, then follow the job live.

        Like the Spring implementation, the connection stays open after a job has finished (a ``done``
        event is sent first); it ends when the client disconnects, the job is deleted or the timeout hits.
        """
        registry = self._registry
        since = parse_last_event_id(last_event_id)

        registry.start_if_absent(job_id)
        # No await between snapshot and subscribe: nothing can slip in between (no gaps, no duplicates).
        backlog = registry.snapshot_since(job_id, since)
        subscription = registry.subscribe(job_id)
        already_completed = registry.is_completed(job_id)

        try:
            for record in backlog:
                yield format_log(record)
            if already_completed:
                yield DONE_EVENT

            loop = asyncio.get_running_loop()
            deadline = loop.time() + timeout_seconds
            while True:
                remaining = deadline - loop.time()
                if remaining <= 0:
                    return
                try:
                    item = await asyncio.wait_for(subscription.queue.get(), timeout=remaining)
                except TimeoutError:
                    return
                if item is CLOSE:
                    return
                if item is DONE:
                    yield DONE_EVENT
                else:
                    yield format_log(item)  # type: ignore[arg-type]
        finally:
            registry.unsubscribe(job_id, subscription)
