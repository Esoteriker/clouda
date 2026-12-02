from __future__ import annotations

from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker, create_async_engine

from app.core.config import Settings


def build_engine(settings: Settings) -> AsyncEngine:
    url = settings.sqlalchemy_url()
    # hide_parameters: never put bound values (e.g. password hashes) into exception messages or logs
    kwargs: dict = {"pool_pre_ping": True, "hide_parameters": True}
    if url.get_backend_name() != "sqlite":
        kwargs.update(pool_size=10, max_overflow=10)  # Hikari's default pool size is 10
    return create_async_engine(url, **kwargs)


def build_session_factory(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    # expire_on_commit=False: ORM objects stay readable after the session closes.
    return async_sessionmaker(engine, expire_on_commit=False)
