from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import DateTime, Enum, ForeignKey, String
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, JSONType
from app.models.enums import JobStatus


class Job(Base):
    """Table ``jobs``.

    Note the legacy column name ``excuted_at`` (sic) - it is what Hibernate created and what the
    frontend sorts by (``sortBy=excutedAt``), so it is kept as is.
    """

    __tablename__ = "jobs"

    id: Mapped[str] = mapped_column(String(255), primary_key=True)
    project_id: Mapped[str] = mapped_column(String(255), ForeignKey("projects.id"), nullable=False)
    user_id: Mapped[str] = mapped_column(String(255), nullable=False)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=False), nullable=True)
    executed_at: Mapped[datetime | None] = mapped_column("excuted_at", DateTime(timezone=False), nullable=True)
    status: Mapped[JobStatus] = mapped_column(
        Enum(JobStatus, native_enum=False, length=255, values_callable=lambda e: [m.value for m in e]),
        nullable=False,
    )
    job_input: Mapped[Any | None] = mapped_column(JSONType, nullable=True)
    # once created, the tool type cannot change
    type: Mapped[str | None] = mapped_column("job_type", String(255), nullable=True)
