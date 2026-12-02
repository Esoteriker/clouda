from __future__ import annotations

from sqlalchemy import Select, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.project import Project
from app.schemas.project import ProjectFilter
from app.utils.query import apply_sort_and_page, blank_to_none

SORTABLE = {
    "id": Project.id,
    "name": Project.name,
    "type": Project.type,
    "createdAt": Project.created_at,
    "updatedAt": Project.updated_at,
    "status": Project.status,
    "userId": Project.user_id,
}


async def get(session: AsyncSession, project_id: str) -> Project | None:
    return await session.get(Project, project_id)


def list_for_user_query(user_id: str, filter: ProjectFilter) -> Select[tuple[Project]]:
    stmt = select(Project).where(Project.user_id == user_id)
    if filter.status is not None:
        stmt = stmt.where(Project.status == filter.status)
    if (type_ := blank_to_none(filter.type)) is not None:
        stmt = stmt.where(func.upper(Project.type) == type_.upper())
    if (search := blank_to_none(filter.search)) is not None:
        stmt = stmt.where(func.lower(Project.name).contains(search.lower(), autoescape=True))
    if filter.created_after is not None:
        stmt = stmt.where(Project.created_at > filter.created_after)
    if filter.created_before is not None:
        stmt = stmt.where(Project.created_at < filter.created_before)
    if filter.updated_after is not None:
        stmt = stmt.where(Project.updated_at > filter.updated_after)
    if filter.updated_before is not None:
        stmt = stmt.where(Project.updated_at < filter.updated_before)
    return apply_sort_and_page(
        stmt,
        sortable=SORTABLE,
        id_column=Project.id,
        sort_by=filter.sort_by,
        sort_direction=filter.sort_direction,
        page=filter.page,
        size=filter.size,
    )
