from __future__ import annotations

import asyncio
import logging

from sqlalchemy import select
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

import app.models  # noqa: F401  (register tables on Base.metadata)
from app.core.config import Settings
from app.core.security import hash_password_async
from app.db.base import Base
from app.models.enums import UserRole
from app.models.user import User

logger = logging.getLogger(__name__)

ROOT_USER_ID = "00000000-0000-0000-0000-000000000000"
MIN_ROOT_PASSWORD_LENGTH = 8


async def create_tables(engine: AsyncEngine, *, attempts: int = 10, delay: float = 3.0) -> None:
    """Create missing tables (the equivalent of Hibernate's ``ddl-auto=update`` for a fresh database).

    Retries for a while so the app can start next to a database container that is still booting.
    """
    for attempt in range(1, attempts + 1):
        try:
            async with engine.begin() as conn:
                await conn.run_sync(Base.metadata.create_all)
            return
        except (OSError, DBAPIError) as exc:  # not reachable yet / "the database system is starting up"
            if attempt == attempts:
                raise
            logger.warning("Database not ready (%s), retry %d/%d in %.0fs", exc, attempt, attempts, delay)
            await asyncio.sleep(delay)


async def seed_root_user(session_factory: async_sessionmaker[AsyncSession], settings: Settings) -> None:
    """Make sure the ``root`` administrator exists (what the Spring app's ``data.sql`` did).

    An existing administrator is left alone. Creating one needs ``ROOT_PASSWORD``: there is deliberately no
    built-in default password.
    """
    async with session_factory() as session:
        exists = await session.scalar(
            select(User.id).where((User.id == ROOT_USER_ID) | (User.email == settings.root_email))
        )
        if exists:
            return
        password = settings.root_password
        if not password:
            raise RuntimeError(
                f"SQL_INIT_MODE=always, but the administrator {settings.root_email} does not exist yet and "
                "ROOT_PASSWORD is not set. Set ROOT_PASSWORD (there is no default password) to create it, "
                "or set SQL_INIT_MODE=never."
            )
        if len(password) < MIN_ROOT_PASSWORD_LENGTH:
            raise RuntimeError(f"ROOT_PASSWORD must be at least {MIN_ROOT_PASSWORD_LENGTH} characters long")
        session.add(
            User(
                id=ROOT_USER_ID,
                email=settings.root_email,
                username="root",
                password=await hash_password_async(password),
                role=UserRole.ADMIN,
                cpu_credit=100,
            )
        )
        await session.commit()
        logger.info("Created administrator %s", settings.root_email)


async def init_database(
    engine: AsyncEngine, session_factory: async_sessionmaker[AsyncSession], settings: Settings
) -> None:
    await create_tables(engine)
    if settings.sql_init_mode.strip().lower() == "always":
        await seed_root_user(session_factory, settings)
