"""HTTP clients for the external tools service (port of ``ToolClient`` and its capability interfaces)."""

from __future__ import annotations

from typing import Any, Protocol

import httpx

from app.utils.svg import extract_svg
from app.utils.tools_json import extract_schematic


class ToolClient:
    """Talks to ``{TOOLS_BASE_URL}/<tool_name>/...``. Subclasses only need to set ``tool_name``."""

    tool_name: str = ""

    def __init__(self, http: httpx.AsyncClient) -> None:
        self._http = http

    async def open_job(self, job_input: dict[str, Any]) -> str:
        """Start a job; returns the raw response body (JSON containing ``jobId``, or a bare id)."""
        response = await self._http.post(f"/{self.tool_name}/openJob", json=job_input)
        response.raise_for_status()
        return response.text

    async def get_job_info(self, job_id: str) -> str:
        response = await self._http.get(f"/{self.tool_name}/jobInfo", params={"jobId": job_id})
        response.raise_for_status()
        return response.text


class _HasJobInfo(Protocol):
    async def get_job_info(self, job_id: str) -> str: ...


class GenericSchematicMixin:
    """``IGenericToolClient``: the tool returns an updated schematic that replaces the project's design."""

    async def get_new_schematic(self: _HasJobInfo, job_id: str) -> dict[str, Any]:  # type: ignore[misc]
        return extract_schematic(await self.get_job_info(job_id))


class SvgFileMixin:
    """``ISVGFileToolClient``: the tool produces an SVG that can be previewed/downloaded."""

    async def download_svg(self: _HasJobInfo, job_id: str) -> str:  # type: ignore[misc]
        return extract_svg(await self.get_job_info(job_id))
