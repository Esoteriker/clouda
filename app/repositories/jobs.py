from __future__ import annotations

from sqlalchemy import ColumnElement, Select, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.job import Job
from app.models.project import Project
from app.models.user import User
from app.schemas.job import JobFilter
from app.utils.query import apply_sort_and_page, blank_to_none

SORTABLE = {
    "id": Job.id,
    "projectId": Job.project_id,
    "userId": Job.user_id,
    "finishedAt": Job.finished_at,
    "excutedAt": Job.executed_at,  # sic - the name the API and the frontend use
    "executedAt": Job.executed_at,
    "status": Job.status,
    "type": Job.type,
}


async def get(session: AsyncSession, job_id: str, *, for_update: bool = False) -> Job | None:
    stmt = select(Job).where(Job.id == job_id)
    if for_update:
        stmt = stmt.with_for_update()
    return await session.scalar(stmt)


async def exists_for_project(session: AsyncSession, project_id: str) -> bool:
    return (await session.scalar(select(Job.id).where(Job.project_id == project_id).limit(1))) is not None


def _conditions(filter: JobFilter) -> list[ColumnElement[bool]]:
    conditions: list[ColumnElement[bool]] = []
    if filter.status is not None:
        conditions.append(Job.status == filter.status)
    if (type_ := blank_to_none(filter.type)) is not None:
        conditions.append(Job.type == type_)
    if (search := blank_to_none(filter.search)) is not None:
        keyword = search.lower()
        conditions.append(
            or_(
                func.lower(Job.type).contains(keyword, autoescape=True),
                func.lower(Project.name).contains(keyword, autoescape=True),
            )
        )
    if filter.finished_after is not None:
        conditions.append(Job.finished_at > filter.finished_after)
    if filter.finished_before is not None:
        conditions.append(Job.finished_at < filter.finished_before)
    if filter.executed_after is not None:
        conditions.append(Job.executed_at > filter.executed_after)
    if filter.executed_before is not None:
        conditions.append(Job.executed_at < filter.executed_before)
    return conditions


def _paged(stmt: Select, filter: JobFilter) -> Select:
    return apply_sort_and_page(
        stmt,
        sortable=SORTABLE,
        id_column=Job.id,
        sort_by=filter.sort_by,
        sort_direction=filter.sort_direction,
        page=filter.page,
        size=filter.size,
    )


def list_by_project_query(project_id: str, filter: JobFilter) -> Select:
    """Rows of ``(Job, owner_email)`` - the owner's email is joined in instead of queried per job."""
    stmt = (
        select(Job, User.email)
        .outerjoin(Project, Project.id == Job.project_id)
        .outerjoin(User, User.id == Job.user_id)
        .where(Job.project_id == project_id, *_conditions(filter))
    )
    return _paged(stmt, filter)


def list_by_user_query(user_id: str, filter: JobFilter) -> Select:
    """Rows of ``(Job, project_name, project_type)``."""
    stmt = (
        select(Job, Project.name, Project.type)
        .outerjoin(Project, Project.id == Job.project_id)
        .where(Job.user_id == user_id, *_conditions(filter))
    )
    return _paged(stmt, filter)
