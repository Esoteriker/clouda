from __future__ import annotations

import json
from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, field_validator, model_validator

from app.models.enums import ProjectStatus
from app.schemas.common import CamelModel, PageParams


class DesignData(BaseModel):
    """The design document stored with a project (``DesignData`` in the Spring app).

    All four keys are always serialized, as ``null`` when absent - the Spring JSON did the same.
    """

    model_config = ConfigDict(extra="ignore")

    version: str | None = None
    elements: dict[str, Any] | None = None
    settings: dict[str, Any] | None = None
    libraries: dict[str, Any] | None = None

    @model_validator(mode="before")
    @classmethod
    def _accept_json_string(cls, value: Any) -> Any:
        # The frontend's client types the payload as "object or string"; accept both.
        if isinstance(value, str):
            try:
                value = json.loads(value)
            except ValueError as exc:
                raise ValueError("designJsonData must be an object or a JSON object string") from exc
        return value


class ElementsRootData(CamelModel):
    add: list[dict[str, Any]] | None = None
    update: list[dict[str, Any]] | None = None
    delete_ids: list[str] | None = None


class SaveRequest(CamelModel):
    project_id: str
    name: str | None = None
    type: str | None = None
    design_json_data: DesignData | None = None


class DeltaSaveRequest(CamelModel):
    project_id: str
    elements_root_data: ElementsRootData | None = None


class ProjectOut(CamelModel):
    id: str
    user_id: str
    name: str | None = None
    type: str | None = None
    status: ProjectStatus
    created_at: datetime | None = None
    updated_at: datetime | None = None
    design_json_data: DesignData | None = None


class ProjectEntityOut(ProjectOut):
    """Response of ``POST /copy``: the Spring app returned the raw entity, including its (unloaded) ``jobs``."""

    jobs: list[Any] | None = None


class ProjectListItem(CamelModel):
    id: str
    user_id: str
    name: str | None = None
    type: str | None = None
    status: ProjectStatus
    created_at: datetime | None = None
    updated_at: datetime | None = None


class ProjectFilter(PageParams):
    status: ProjectStatus | None = None
    type: str | None = None
    search: str | None = None
    created_after: datetime | None = None
    created_before: datetime | None = None
    updated_after: datetime | None = None
    updated_before: datetime | None = None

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
