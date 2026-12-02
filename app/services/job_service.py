"""Job lifecycle: start a tool run, track it, finish it (port of ``JobServiceImpl`` + the ``openJob`` controller flow)."""

from __future__ import annotations

import json
import logging
from typing import Any

import httpx
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import Settings
from app.core.errors import AppError, BadRequestError, ConflictError, ForbiddenError, JsonError, NotFoundError
from app.core.principal import CurrentUser
from app.models.enums import JobStatus, ProjectStatus
from app.models.job import Job
from app.repositories import jobs, projects, users
from app.schemas.job import JobFilter, JobListItemByProject, JobListItemByUser, OpenJobRequest
from app.schemas.project import DesignData
from app.services.email_service import EmailService, EmailType
from app.services.log_registry import JobLogRegistry
from app.services.tools.base import GenericSchematicMixin, SvgFileMixin
from app.services.tools.registry import ToolClientRegistry, UnknownToolError
from app.utils.api_error import generate_job_api_error_response
from app.utils.tasks import spawn
from app.utils.time import now_local
from app.utils.tools_json import wrap_onocs_json

logger = logging.getLogger(__name__)


def parse_job_id(raw: str) -> str:
    """The tool answers ``{"jobId": "..."}``; a bare body is taken as the id itself."""
    if not raw or not raw.strip():
        raise AppError("Tools service returned an empty response instead of a job id", 502)
    try:
        node = json.loads(raw)
    except ValueError:
        logger.error("Failed to parse jobId response JSON, using the raw body as job id")
        return raw
    if isinstance(node, dict) and node.get("jobId") is not None:
        return str(node["jobId"])
    return raw


class JobService:
    def __init__(
        self,
        *,
        settings: Settings,
        session_factory: async_sessionmaker[AsyncSession],
        tools: ToolClientRegistry,
        logs: JobLogRegistry,
        email: EmailService,
    ) -> None:
        self._settings = settings
        self._sf = session_factory
        self._tools = tools
        self._logs = logs
        self._email = email

    # -- queries ------------------------------------------------------------------------------
    # A job is visible to whoever started it, to the owner of its project and to administrators. Anybody else gets
    # the same answer as for a job that does not exist (404), so ids cannot be probed.
    @staticmethod
    async def _accessible_job(session: AsyncSession, job_id: str, caller: CurrentUser) -> Job | None:
        job = await jobs.get(session, job_id)
        if job is None or caller.can_access(job.user_id):
            return job
        project = await projects.get(session, job.project_id)
        if project is not None and caller.can_access(project.user_id):
            return job
        return None

    async def require_job(self, job_id: str, caller: CurrentUser) -> Job:
        async with self._sf() as session:
            job = await self._accessible_job(session, job_id, caller)
        if job is None:
            raise NotFoundError(f"Job not found: {job_id}")
        return job

    async def get_jobs_by_project(
        self, project_id: str, filter: JobFilter, caller: CurrentUser
    ) -> list[JobListItemByProject]:
        async with self._sf() as session:
            project = await projects.get(session, project_id)
            if project is None or not caller.can_access(project.user_id):
                return []  # as for a project that does not exist
            rows = (await session.execute(jobs.list_by_project_query(project_id, filter))).all()
        return [
            JobListItemByProject(
                id=job.id,
                user_id=job.user_id,
                user_email=owner_email,
                type=job.type,
                status=job.status,
                finished_at=job.finished_at,
                executed_at=job.executed_at,
            )
            for job, owner_email in rows
        ]

    async def get_jobs_by_user(self, user_id: str, filter: JobFilter, caller: CurrentUser) -> list[JobListItemByUser]:
        if not caller.can_access(user_id):
            raise ForbiddenError("Access Denied")
        async with self._sf() as session:
            rows = (await session.execute(jobs.list_by_user_query(user_id, filter))).all()
        return [
            JobListItemByUser(
                id=job.id,
                project_id=job.project_id,
                project_name=project_name,
                project_type=project_type,
                type=job.type,
                status=job.status,
                finished_at=job.finished_at,
                executed_at=job.executed_at,
            )
            for job, project_name, project_type in rows
        ]

    # -- starting a job -----------------------------------------------------------------------
    async def open_job(self, tool_type: str, request: OpenJobRequest, caller: CurrentUser) -> str:
        """Start a run of ``tool_type`` on a project and return the new job id.

        The caller must own the project (404 otherwise) and start the job as themselves: ``userId`` is who is
        billed and notified, so naming somebody else is a 403 - unless the caller is an administrator.

        Failures that come from the tools service are re-raised as :class:`JsonError` carrying the
        service's own status/body; the project is put back to IDLE if the start did not succeed.
        """
        try:
            client = self._tools.get_client(tool_type)
        except UnknownToolError as exc:
            raise JsonError(400, {"message": str(exc)}) from exc

        async with self._sf() as session:
            project = await projects.get(session, request.project_id)
            if project is None or not caller.can_access(project.user_id):
                raise NotFoundError(f"Project not found: {request.project_id}")
            if not caller.can_access(request.user_id):
                raise ForbiddenError("Access Denied")
            if project.status == ProjectStatus.BUSY:
                # a running job already owns this project
                raise JsonError(400, {"message": "Project is in progress, cannot open job"})
            user = await users.get(session, request.user_id)
            if user is None:
                raise NotFoundError(f"User not found with id: {request.user_id}")
            design = project.design_json_data
            user_email = user.email

        job_input = wrap_onocs_json(design)
        try:
            job_id = parse_job_id(await client.open_job(job_input))
            await self._record_started_job(request, job_id, tool_type, job_input)
        except Exception as exc:
            await self.reboot_project_if_start_job_failed(request.project_id)
            failure = self._start_failure(exc)
            if failure is exc:
                raise
            raise failure from exc

        self._email.send_email_in_background(
            EmailType.JOB_STARTED, user_email, {"actionUrl": self._settings.job_log_url}
        )
        self._logs.start_if_absent(job_id)  # start buffering this job's logs
        return job_id

    async def _record_started_job(
        self, request: OpenJobRequest, job_id: str, tool_type: str, job_input: dict[str, Any]
    ) -> None:
        now = now_local()
        async with self._sf() as session:
            project = await projects.get(session, request.project_id)
            if project is None:
                raise NotFoundError(f"Project not found: {request.project_id}")
            project.status = ProjectStatus.BUSY
            project.updated_at = now
            session.add(
                Job(
                    id=job_id,
                    user_id=request.user_id,
                    project_id=request.project_id,
                    status=JobStatus.RUNNING,
                    executed_at=now,
                    type=tool_type,
                    job_input=job_input,
                )
            )
            await session.commit()

    @staticmethod
    def _start_failure(exc: Exception) -> Exception:
        if isinstance(exc, httpx.HTTPStatusError):
            status = exc.response.status_code
            return JsonError(status if status >= 400 else 502, generate_job_api_error_response("Job start failed", exc))
        if isinstance(exc, httpx.HTTPError):  # connection refused, timeout, DNS ...
            return JsonError(502, generate_job_api_error_response("Cannot connect to tools service", exc))
        return exc  # our own failure (database, ...): reported as a regular server error

    async def reboot_project_if_start_job_failed(self, project_id: str) -> None:
        try:
            async with self._sf() as session:
                project = await projects.get(session, project_id)
                if project is not None:
                    project.status = ProjectStatus.IDLE
                    project.updated_at = now_local()
                    await session.commit()
        except Exception:
            logger.exception("Could not reset project %s after a failed job start", project_id)

    # -- deleting -----------------------------------------------------------------------------
    async def delete_job(self, job_id: str, caller: CurrentUser) -> None:
        async with self._sf() as session:
            job = await self._accessible_job(session, job_id, caller)
            if job is None:
                raise NotFoundError(f"Job not found: {job_id}")
            if job.status == JobStatus.RUNNING:
                raise ConflictError("Job can not be deleted in progress.")
            await session.delete(job)
            await session.commit()
        self._logs.remove_job_state(job_id)

    # -- finishing (called when the job's "Exit" log message arrives) -------------------------
    async def mark_finished(self, job_id: str, failed: bool, num_logs: int | None) -> None:
        async with self._sf() as session:
            job = await jobs.get(session, job_id, for_update=True)
            if job is None:
                return
            if job.status in (JobStatus.TERMINATED, JobStatus.FAILED):
                logger.info("Job %s already finished - ignoring duplicate finish event", job_id)
                return

            new_status = JobStatus.FAILED if failed else JobStatus.TERMINATED
            now = now_local()
            job.status = new_status
            job.finished_at = now

            project = await projects.get(session, job.project_id)
            if project is not None:
                project.status = ProjectStatus.IDLE
                project.updated_at = now
            owner = await users.get(session, job.user_id)
            owner_email = owner.email if owner is not None else None
            project_id, tool_type = job.project_id, job.type
            await session.commit()

        logger.info("Marked job %s as finished. failed=%s, numLogs=%s", job_id, failed, num_logs)
        if owner_email is not None:
            self._email.send_email_in_background(
                EmailType.JOB_FAILURE if failed else EmailType.JOB_COMPLETED,
                owner_email,
                {"actionUrl": self._settings.job_log_url},
            )
        if new_status is JobStatus.TERMINATED:
            spawn(self._store_tool_output(job_id, project_id, tool_type), name=f"job-output-{job_id}")

    async def _store_tool_output(self, job_id: str, project_id: str, tool_type: str | None) -> None:
        """For tools that return a new schematic, replace the project's design with it."""
        try:
            client = self._tools.get_client(tool_type)
        except UnknownToolError:
            logger.error("No client found for tool type: %s", tool_type)
            return
        if not isinstance(client, GenericSchematicMixin):
            return

        new_design = DesignData.model_validate(await client.get_new_schematic(job_id))
        logger.info("New schematic for job %s received", job_id)
        async with self._sf() as session:
            project = await projects.get(session, project_id)
            if project is None:
                logger.warning("Project %s vanished before job %s output could be stored", project_id, job_id)
                return
            project.design_json_data = new_design.model_dump()
            project.updated_at = now_local()
            await session.commit()

    # -- outputs --------------------------------------------------------------------------------
    async def get_svg(self, job_id: str, caller: CurrentUser) -> str:
        job = await self.require_job(job_id, caller)
        try:
            client = self._tools.get_client(job.type)
        except UnknownToolError as exc:
            raise BadRequestError(str(exc)) from exc
        if not isinstance(client, SvgFileMixin):
            raise BadRequestError("Client does not support SVG download")
        try:
            return await client.download_svg(job_id)
        except httpx.HTTPError as exc:
            raise AppError(f"Failed to fetch job output from the tools service: {exc}", 502) from exc
