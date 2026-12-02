"""Project CRUD and design saving (port of ``ProjectServiceImpl``).

Every method that acts for a user takes the ``caller``: a project belongs to the user in ``user_id`` and only that
user and administrators may use it. Somebody else's project is answered exactly like one that does not exist
(404) - no hint that the id is real. Asking for another user's list / creating a project for another user is a 403.
"""

from __future__ import annotations

import copy
from typing import Any

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.errors import BadRequestError, ConflictError, ForbiddenError, NotFoundError
from app.core.principal import CurrentUser
from app.models.enums import ProjectStatus
from app.models.project import Project
from app.repositories import jobs, projects
from app.schemas.project import (
    DeltaSaveRequest,
    DesignData,
    ProjectFilter,
    ProjectListItem,
    SaveRequest,
)
from app.utils.time import now_local

MAX_NAME_LENGTH = 100


def _design(project: Project) -> DesignData:
    return DesignData.model_validate(project.design_json_data or {})


def _require_self_or_admin(caller: CurrentUser, user_id: str) -> None:
    if not caller.can_access(user_id):
        raise ForbiddenError("Access Denied")


class ProjectService:
    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._sf = session_factory

    @staticmethod
    async def _require(session: AsyncSession, project_id: str, caller: CurrentUser) -> Project:
        project = await projects.get(session, project_id)
        if project is None or not caller.can_access(project.user_id):
            raise NotFoundError("Project not found")
        return project

    async def create(self, user_id: str, caller: CurrentUser) -> str:
        _require_self_or_admin(caller, user_id)
        now = now_local()
        project = Project(
            user_id=user_id,
            status=ProjectStatus.IDLE,
            created_at=now,
            updated_at=now,
            design_json_data=DesignData().model_dump(),
        )
        async with self._sf() as session:
            session.add(project)
            await session.commit()
        return project.id

    async def save(self, request: SaveRequest, caller: CurrentUser) -> None:
        async with self._sf() as session:
            project = await self._require(session, request.project_id, caller)
            if project.status == ProjectStatus.BUSY:
                raise ConflictError("Project can not be edited and saved when busy.")

            project.name = request.name
            project.type = request.type

            # Only the parts present in the request overwrite what is stored.
            design = _design(project)
            incoming = request.design_json_data
            if incoming is not None:
                if incoming.version is not None:
                    design.version = incoming.version
                if incoming.settings is not None:
                    design.settings = incoming.settings
                if incoming.elements is not None:
                    design.elements = incoming.elements
                if incoming.libraries is not None:
                    design.libraries = incoming.libraries
            project.design_json_data = design.model_dump()
            project.updated_at = now_local()
            await session.commit()

    async def delta_save(self, request: DeltaSaveRequest, caller: CurrentUser) -> None:
        """Apply an incremental change to ``elements``: delete ids, then add, then update (all by element id)."""
        async with self._sf() as session:
            project = await self._require(session, request.project_id, caller)
            design = _design(project)
            delta = request.elements_root_data
            if delta is not None:
                elements: dict[str, Any] = dict(design.elements or {})
                for element_id in delta.delete_ids or []:
                    elements.pop(element_id, None)
                for element in delta.add or []:
                    elements.update(element)
                for element in delta.update or []:
                    elements.update(element)
                design.elements = elements
            project.design_json_data = design.model_dump()
            project.updated_at = now_local()
            await session.commit()

    async def rename(self, project_id: str, new_name: str | None, caller: CurrentUser) -> None:
        async with self._sf() as session:
            project = await self._require(session, project_id, caller)
            if project.status == ProjectStatus.BUSY:
                raise ConflictError("Project can not be renamed when busy.")
            if new_name is None or not new_name.strip():
                raise BadRequestError("New name must not be empty.")
            if len(new_name) > MAX_NAME_LENGTH:
                raise BadRequestError(f"New name must not exceed {MAX_NAME_LENGTH} characters.")
            if project.name == new_name:
                raise BadRequestError("New name must be different from the current name.")
            project.name = new_name
            project.updated_at = now_local()
            await session.commit()

    async def get_by_id(self, project_id: str, caller: CurrentUser) -> Project | None:
        """The project, or ``None`` if it does not exist *or is not the caller's*."""
        async with self._sf() as session:
            project = await projects.get(session, project_id)
        return project if project is not None and caller.can_access(project.user_id) else None

    async def get_by_user(self, user_id: str, filter: ProjectFilter, caller: CurrentUser) -> list[ProjectListItem]:
        _require_self_or_admin(caller, user_id)
        async with self._sf() as session:
            rows = (await session.scalars(projects.list_for_user_query(user_id, filter))).all()
        return [ProjectListItem.model_validate(row) for row in rows]

    async def delete(self, project_id: str, caller: CurrentUser) -> None:
        async with self._sf() as session:
            project = await self._require(session, project_id, caller)
            if project.status == ProjectStatus.BUSY:
                raise ConflictError("Project can not be deleted when busy.")
            if await jobs.exists_for_project(session, project_id):
                raise ConflictError(
                    "Cannot delete project as it is referenced by other jobs, please delete job first."
                )
            try:
                await session.delete(project)
                await session.commit()
            except IntegrityError as exc:
                await session.rollback()
                raise ConflictError("Delete project failed.") from exc

    async def copy_by_id(self, project_id: str, caller: CurrentUser) -> Project:
        """Duplicate a project. The copy belongs to the original's owner, also when an administrator makes it."""
        async with self._sf() as session:
            original = await self._require(session, project_id, caller)
            now = now_local()
            duplicate = Project(
                name=f"{original.name} - Copy" if original.name else "Copy",
                type=original.type,
                user_id=original.user_id,
                status=ProjectStatus.IDLE,
                design_json_data=copy.deepcopy(original.design_json_data),
                created_at=now,
                updated_at=now,
            )
            session.add(duplicate)
            await session.commit()
        return duplicate

    async def reboot(self, project_id: str, caller: CurrentUser) -> None:
        """Force a project back to IDLE (e.g. after a job that never reported its end)."""
        async with self._sf() as session:
            project = await self._require(session, project_id, caller)
            project.status = ProjectStatus.IDLE
            project.updated_at = now_local()
            await session.commit()
