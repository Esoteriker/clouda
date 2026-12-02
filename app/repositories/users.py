from __future__ import annotations

from collections.abc import Iterable

from sqlalchemy import Select, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.user import User
from app.schemas.user import UserFilter
from app.utils.query import apply_sort_and_page, blank_to_none

SORTABLE = {
    "id": User.id,
    "email": User.email,
    "username": User.username,
    "role": User.role,
    "cpuCredit": User.cpu_credit,
}


async def get(session: AsyncSession, user_id: str) -> User | None:
    return await session.get(User, user_id)


async def get_by_email(session: AsyncSession, email: str) -> User | None:
    return await session.scalar(select(User).where(User.email == email))


async def exists_by_email(session: AsyncSession, email: str) -> bool:
    return (await session.scalar(select(User.id).where(User.email == email).limit(1))) is not None


async def emails_by_id(session: AsyncSession, user_ids: Iterable[str]) -> dict[str, str]:
    ids = set(user_ids)
    if not ids:
        return {}
    rows = await session.execute(select(User.id, User.email).where(User.id.in_(ids)))
    return {user_id: email for user_id, email in rows}


def list_query(filter: UserFilter) -> Select[tuple[User]]:
    stmt = select(User)
    if filter.role is not None:
        stmt = stmt.where(User.role == filter.role)
    if (search := blank_to_none(filter.search)) is not None:
        keyword = search.lower()
        stmt = stmt.where(
            or_(
                func.lower(User.username).contains(keyword, autoescape=True),
                func.lower(User.email).contains(keyword, autoescape=True),
            )
        )
    if filter.min_cpu_credit is not None:
        stmt = stmt.where(User.cpu_credit >= filter.min_cpu_credit)
    if filter.max_cpu_credit is not None:
        stmt = stmt.where(User.cpu_credit <= filter.max_cpu_credit)
    return apply_sort_and_page(
        stmt,
        sortable=SORTABLE,
        id_column=User.id,
        sort_by=filter.sort_by,
        sort_direction=filter.sort_direction,
        page=filter.page,
        size=filter.size,
    )
