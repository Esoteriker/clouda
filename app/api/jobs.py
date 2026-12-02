"""``/api/jobs`` - job queries, starting jobs, log streaming and outputs.

Every endpoint needs a login and a job is only visible to whoever started it, to the owner of its project and to
administrators - with one exception: the log stream, which stays public unless ``LOG_STREAM_REQUIRES_LOGIN`` is set
(the browser's ``EventSource`` cannot refresh the short-lived access token; see the README).
"""

from __future__ import annotations

import json
import re
from typing import Annotated, Any

from fastapi import APIRouter, Query, Request, Response
from fastapi.responses import JSONResponse, StreamingResponse

from app.api.deps import CurrentUserDep, ServicesDep, caller_from_request
from app.schemas.job import JobFilter, JobListItemByProject, JobListItemByUser, JobOut, OpenJobRequest
from app.services.tools.registry import UnknownToolError
from app.utils.api_error import generate_job_api_error_response

router = APIRouter(tags=["job"])

JobIdQuery = Annotated[str, Query(alias="jobId")]
_SVG_CONTENT_TYPE = "image/svg+xml; charset=UTF-8"


# -- queries ----------------------------------------------------------------------------------------
@router.get("/project/{project_id}/jobs", response_model=list[JobListItemByProject])
async def get_jobs_by_project(
    project_id: str, filter: Annotated[JobFilter, Query()], services: ServicesDep, caller: CurrentUserDep
) -> list[JobListItemByProject]:
    """Jobs of a project - empty for a project that is not the caller's, exactly as for one that does not exist."""
    return await services.jobs.get_jobs_by_project(project_id, filter, caller)


@router.get("/user/{user_id}/jobs", response_model=list[JobListItemByUser])
async def get_jobs_by_user(
    user_id: str, filter: Annotated[JobFilter, Query()], services: ServicesDep, caller: CurrentUserDep
) -> list[JobListItemByUser]:
    """The jobs ``user_id`` started - the caller themselves (administrators may ask for anybody)."""
    return await services.jobs.get_jobs_by_user(user_id, filter, caller)


@router.delete("/delete")
async def delete_job(services: ServicesDep, caller: CurrentUserDep, job_id: JobIdQuery) -> dict[str, str]:
    await services.jobs.delete_job(job_id, caller)
    return {"message": "Delete job successful"}


# -- talking to the tools service ---------------------------------------------------------------------
@router.post("/openJob/{tool_type}")
async def open_job(
    tool_type: str, body: OpenJobRequest, services: ServicesDep, caller: CurrentUserDep
) -> dict[str, Any]:
    """Start a tool run on one of the caller's projects (``userId`` must be the caller; administrators may name anybody)."""
    job_id = await services.jobs.open_job(tool_type, body, caller)
    return {"message": "Job start successful", "jobId": job_id}


@router.get("/jobInfo/{tool_type}")
async def job_info(tool_type: str, services: ServicesDep, caller: CurrentUserDep, job_id: JobIdQuery) -> Any:
    try:
        client = services.tools.get_client(tool_type)
    except UnknownToolError as exc:
        return JSONResponse(status_code=400, content={"message": str(exc)})
    await services.jobs.require_job(job_id, caller)  # 404 unless it is the caller's job

    try:
        raw = await client.get_job_info(job_id)
    except Exception as exc:  # any failure talking to the tools service is a bad gateway
        return JSONResponse(
            status_code=502, content=generate_job_api_error_response("Failed to fetch job info", exc)
        )

    raw_data: Any
    if not raw or not raw.strip():
        raw_data = {"hint": "No job info received from tool service"}
    else:
        try:
            raw_data = json.loads(raw)
        except ValueError:
            raw_data = raw  # not JSON: hand it through as text
    return {"message": "Job info fetched successfully", "rawData": raw_data}


# -- log stream (SSE) ---------------------------------------------------------------------------------
@router.get("/{job_id}/logs/stream", response_class=StreamingResponse)
async def stream_logs(job_id: str, request: Request, services: ServicesDep) -> StreamingResponse:
    """Server-Sent Events: ``log`` events (id = sequence number) and a ``done`` event when the job ends.

    Reconnecting clients resume from the ``Last-Event-ID`` header. Public by default; with
    ``LOG_STREAM_REQUIRES_LOGIN=true`` it needs a login and the job must be the caller's.
    """
    if services.settings.log_stream_requires_login:
        caller = await caller_from_request(request, services)
        await services.jobs.require_job(job_id, caller)

    events = services.log_stream.stream(
        job_id, request.headers.get("last-event-id"), services.settings.sse_timeout_seconds
    )
    return StreamingResponse(
        events,
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


# -- outputs ------------------------------------------------------------------------------------------
@router.get("/output/svg/preview", response_class=Response, responses={200: {"content": {"image/svg+xml": {}}}})
async def preview_svg(services: ServicesDep, caller: CurrentUserDep, job_id: JobIdQuery) -> Response:
    svg = await services.jobs.get_svg(job_id, caller)
    return Response(content=svg.encode("utf-8"), headers={"Content-Type": _SVG_CONTENT_TYPE})


@router.get("/output/svg/download", response_class=Response, responses={200: {"content": {"image/svg+xml": {}}}})
async def download_svg(services: ServicesDep, caller: CurrentUserDep, job_id: JobIdQuery) -> Response:
    svg = await services.jobs.get_svg(job_id, caller)
    filename = re.sub(r"[^A-Za-z0-9._-]", "_", job_id) + ".svg"
    return Response(
        content=svg.encode("utf-8"),
        headers={
            "Content-Type": _SVG_CONTENT_TYPE,
            "Content-Disposition": f'attachment; filename="{filename}"',
        },
    )


# -- single job (declared last so it never shadows the fixed paths above) ----------------------------------
@router.get("/{job_id}", response_model=JobOut)
async def get_job(job_id: str, services: ServicesDep, caller: CurrentUserDep) -> JobOut:
    return JobOut.model_validate(await services.jobs.require_job(job_id, caller))
