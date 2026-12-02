from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import Field, field_validator

from app.models.enums import JobStatus
from app.schemas.common import CamelModel, PageParams

# NOTE: the JSON field is spelled "excutedAt" (sic) - that is what the API and the frontend use.


class OpenJobRequest(CamelModel):
    user_id: str = Field(min_length=1)
    project_id: str = Field(min_length=1)


class JobOut(CamelModel):
    id: str
    user_id: str
    project_id: str
    type: str | None = None
    status: JobStatus
    finished_at: datetime | None = None
    executed_at: datetime | None = Field(default=None, alias="excutedAt")
    job_input: Any = None


class JobListItemByProject(CamelModel):
    id: str
    user_id: str
    user_email: str | None = None
    type: str | None = None
    status: JobStatus
    finished_at: datetime | None = None
    executed_at: datetime | None = Field(default=None, alias="excutedAt")


class JobListItemByUser(CamelModel):
    id: str
    project_id: str
    project_name: str | None = None
    project_type: str | None = None
    type: str | None = None
    status: JobStatus
    finished_at: datetime | None = None
    executed_at: datetime | None = Field(default=None, alias="excutedAt")


class JobFilter(PageParams):
    status: JobStatus | None = None
    type: str | None = None
    search: str | None = None
    finished_after: datetime | None = None
    finished_before: datetime | None = None
    executed_after: datetime | None = None
    executed_before: datetime | None = None

    @field_validator("status", mode="before")
    @classmethod
    def _status(cls, value: Any) -> Any:
        if isinstance(value, str):
            return value.strip().upper() or None
        return value

    @field_validator("type", mode="before")
    @classmethod
    def _type(cls, value: Any) -> Any:
        return None if isinstance(value, str) and not value.strip() else value
