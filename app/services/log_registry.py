"""In-memory log buffer + live fan-out per job (port of ``JobLogRegistry``).

* Every job gets a monotonically increasing sequence number per log line; the number doubles as the
  SSE event id so a reconnecting client can resume with ``Last-Event-ID``.
* The newest ``max_per_job`` lines are kept for replay.
* Live subscribers (one per open SSE connection) receive new lines through a bounded queue.

Everything here runs on the single asyncio event loop and never awaits while touching shared
state, so no locking is needed (the Java version needed ``synchronized`` / concurrent maps).
The state is per process: run a single worker, exactly as with the Spring app.
"""

from __future__ import annotations

import asyncio
import logging
from collections import deque
from dataclasses import dataclass, field
from itertools import islice
from typing import Any, Final

from app.schemas.log import GelfLogEntry

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class LogRecord:
    """The part of a GELF entry that is ever sent to clients (``SimplifiedLogInfoDto``)."""

    seq: int
    created: str | None
    message: str | None
    terminate_exit_state: int | None = None
    terminate_elapsed_time: int | None = None
    terminate_num_log_entries: int | None = None

    @classmethod
    def from_entry(cls, seq: int, entry: GelfLogEntry) -> LogRecord:
        terminate = entry.terminate_message
        return cls(
            seq=seq,
            created=entry.at_timestamp if entry.at_timestamp is not None else entry.created,
            message=entry.message,
            terminate_exit_state=terminate.exit_state if terminate else None,
            terminate_elapsed_time=terminate.elapsed_time if terminate else None,
            terminate_num_log_entries=terminate.num_log_entries if terminate else None,
        )

    def to_payload(self) -> dict[str, Any]:
        return {
            "seq": self.seq,
            "simplifiedLogEntryInfo": {
                "created": self.created,
                "message": self.message,
                "terminateExitState": self.terminate_exit_state,
                "terminateElapsedTime": self.terminate_elapsed_time,
                "terminateNumLogEntries": self.terminate_num_log_entries,
            },
        }


class _Marker:
    def __init__(self, name: str) -> None:
        self.name = name

    def __repr__(self) -> str:  # pragma: no cover
        return f"<{self.name}>"


DONE: Final = _Marker("done")  # job finished -> emit a ``done`` event
CLOSE: Final = _Marker("close")  # end the stream (job deleted, or the subscriber fell too far behind)

QueueItem = LogRecord | _Marker


@dataclass(eq=False)
class Subscription:
    queue: asyncio.Queue[QueueItem] = field(default_factory=lambda: asyncio.Queue(maxsize=10_000))


class JobLogRegistry:
    def __init__(self, max_per_job: int = 1_000_000, subscriber_queue_size: int = 10_000) -> None:
        self._max_per_job = max_per_job
        self._queue_size = subscriber_queue_size
        self._seqs: dict[str, int] = {}
        self._buffers: dict[str, deque[LogRecord]] = {}
        self._subscribers: dict[str, set[Subscription]] = {}
        self._completed: set[str] = set()

    # -- job lifecycle --------------------------------------------------------------------------
    def start_if_absent(self, job_id: str) -> None:
        self._seqs.setdefault(job_id, 0)
        self._buffers.setdefault(job_id, deque(maxlen=self._max_per_job))
        self._subscribers.setdefault(job_id, set())

    def append(self, job_id: str, entry: GelfLogEntry) -> int:
        """Store a log line and push it to live subscribers. Returns its sequence number (-1 if the job is unknown)."""
        buffer = self._buffers.get(job_id)
        if buffer is None:
            return -1
        seq = self._seqs[job_id] + 1
        self._seqs[job_id] = seq
        record = LogRecord.from_entry(seq, entry)
        buffer.append(record)  # deque(maxlen) silently drops the oldest line when full
        self._publish(job_id, record)
        return seq

    def complete(self, job_id: str) -> None:
        """Mark the job finished and tell every connected client (``done`` event)."""
        self._completed.add(job_id)
        self._publish(job_id, DONE)

    def is_completed(self, job_id: str) -> bool:
        return job_id in self._completed

    def remove_job_state(self, job_id: str) -> None:
        """Forget a job (it was deleted): end its streams and free the memory."""
        for subscription in self._subscribers.pop(job_id, set()):
            self._offer(subscription, CLOSE)
        self._seqs.pop(job_id, None)
        self._buffers.pop(job_id, None)
        self._completed.discard(job_id)

    # -- reading ----------------------------------------------------------------------------------
    def snapshot_since(self, job_id: str, since_seq: int) -> list[LogRecord]:
        """All buffered lines with ``seq > since_seq``, oldest first."""
        buffer = self._buffers.get(job_id)
        if not buffer:
            return []
        # sequence numbers are consecutive, so the position of a seq in the deque is seq - first_seq
        skip = max(0, since_seq + 1 - buffer[0].seq)
        return list(islice(buffer, skip, None))

    def subscribe(self, job_id: str) -> Subscription:
        subscription = Subscription(queue=asyncio.Queue(maxsize=self._queue_size))
        self._subscribers.setdefault(job_id, set()).add(subscription)
        return subscription

    def unsubscribe(self, job_id: str, subscription: Subscription) -> None:
        subscribers = self._subscribers.get(job_id)
        if subscribers is not None:
            subscribers.discard(subscription)

    def subscriber_count(self, job_id: str) -> int:
        return len(self._subscribers.get(job_id, ()))

    # -- internals ------------------------------------------------------------------------------
    def _publish(self, job_id: str, item: QueueItem) -> None:
        for subscription in list(self._subscribers.get(job_id, ())):
            self._offer(subscription, item)

    def _offer(self, subscription: Subscription, item: QueueItem) -> None:
        try:
            subscription.queue.put_nowait(item)
        except asyncio.QueueFull:
            # A client that cannot keep up must not hold memory (or the RabbitMQ consumer) hostage:
            # cut it off. Its EventSource reconnects with Last-Event-ID and replays from the buffer.
            while not subscription.queue.empty():
                subscription.queue.get_nowait()
            subscription.queue.put_nowait(CLOSE)
            logger.warning("SSE subscriber too slow, closing its stream (it can resume with Last-Event-ID)")
