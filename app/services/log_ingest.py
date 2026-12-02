"""Turn one RabbitMQ log message into registry updates / job completion (port of ``LogListener``)."""

from __future__ import annotations

import logging

from app.schemas.log import GelfLogEntry
from app.services.job_service import JobService
from app.services.log_registry import JobLogRegistry

logger = logging.getLogger(__name__)

RK_PREFIX = "logs.jobs."
EXIT_TAG = "Exit"


def extract_job_id_from_routing_key(routing_key: str | None) -> str | None:
    """Routing keys look like ``logs.jobs.<jobId>``."""
    if routing_key is None or not routing_key.strip():
        return None
    key = routing_key.strip()
    if not key.startswith(RK_PREFIX) or len(key) == len(RK_PREFIX):
        return None
    return key[len(RK_PREFIX):]


class LogIngestService:
    def __init__(self, registry: JobLogRegistry, jobs: JobService) -> None:
        self._registry = registry
        self._jobs = jobs

    async def on_log(self, entry: GelfLogEntry, routing_key: str | None) -> None:
        tag = entry.tag
        is_exit = tag == EXIT_TAG

        if not is_exit and tag is not None and tag.strip():
            job_id: str | None = tag  # the tool tags every line with its job id
        else:
            job_id = extract_job_id_from_routing_key(routing_key)
            if job_id is None:
                return

        if not is_exit:
            self._registry.start_if_absent(job_id)
            self._registry.append(job_id, entry)
            return

        # The tool's last message: tell connected clients, then close the job in the database.
        self._registry.complete(job_id)
        terminate = entry.terminate_message
        if terminate is None:
            logger.error("Exit message for job %s carries no terminateMessage; marking the job as failed", job_id)
            await self._jobs.mark_finished(job_id, True, None)
            return
        await self._jobs.mark_finished(job_id, terminate.exit_state == 1, terminate.num_log_entries)
