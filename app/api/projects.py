"""``/api/projects`` - every endpoint requires authentication, and a project is only usable by its owner (and admins)."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Query

from app.api.deps import CurrentUserDep, ServicesDep, get_current_user
from app.core.errors import NotFoundError
from app.schemas.project import (
    DeltaSaveRequest,
    ProjectEntityOut,
    ProjectFilter,
    ProjectListItem,
    ProjectOut,
    SaveRequest,
)

# (the router-wide dependency is a safety net: a new endpoint cannot accidentally be public)
router = APIRouter(tags=["project"], dependencies=[Depends(get_current_user)])


@router.post("/create-project")
async def create_project(
    services: ServicesDep, caller: CurrentUserDep, user_id: Annotated[str, Query(alias="userId")]
) -> dict[str, str]:
    """Create an empty project for ``userId`` - which must be the caller (administrators may name anybody)."""
    return {"projectId": await services.projects.create(user_id, caller)}


@router.post("/save-project")
async def save_project(body: SaveRequest, services: ServicesDep, caller: CurrentUserDep) -> dict[str, str]:
    await services.projects.save(body, caller)
    return {"message": "Save successful"}


@router.post("/delta-save-project")
async def delta_save_project(body: DeltaSaveRequest, services: ServicesDep, caller: CurrentUserDep) -> dict[str, str]:
    await services.projects.delta_save(body, caller)
    return {"message": "Save successful"}


@router.put("/{project_id}/rename")
async def rename_project(
    project_id: str,
    services: ServicesDep,
    caller: CurrentUserDep,
    new_name: Annotated[str | None, Query(alias="newName")] = None,
) -> dict[str, str]:
    await services.projects.rename(project_id, new_name, caller)
    return {"message": "Rename successful"}


@router.get("/user/{user_id}", response_model=list[ProjectListItem])
async def get_projects_by_user(
    user_id: str, filter: Annotated[ProjectFilter, Query()], services: ServicesDep, caller: CurrentUserDep
) -> list[ProjectListItem]:
    """The projects of ``user_id`` - the caller themselves (administrators may ask for anybody)."""
    return await services.projects.get_by_user(user_id, filter, caller)


@router.get("/{project_id}", response_model=ProjectOut)
async def get_project(project_id: str, services: ServicesDep, caller: CurrentUserDep) -> ProjectOut:
    project = await services.projects.get_by_id(project_id, caller)
    if project is None:  # missing, or somebody else's
        raise NotFoundError(f"Project not found: {project_id}")
    return ProjectOut.model_validate(project)


@router.delete("/delete")
async def delete_project(
    services: ServicesDep, caller: CurrentUserDep, project_id: Annotated[str, Query(alias="projectId")]
) -> dict[str, str]:
    await services.projects.delete(project_id, caller)
    return {"message": "Delete successful"}


@router.post("/copy", response_model=ProjectEntityOut)
async def copy_project(
    services: ServicesDep, caller: CurrentUserDep, project_id: Annotated[str, Query(alias="projectId")]
) -> ProjectEntityOut:
    return ProjectEntityOut.model_validate(await services.projects.copy_by_id(project_id, caller))


@router.post("/{project_id}/reboot")
async def reboot_project(project_id: str, services: ServicesDep, caller: CurrentUserDep) -> dict[str, str]:
    await services.projects.reboot(project_id, caller)
    return {"message": "Reboot project successful"}
