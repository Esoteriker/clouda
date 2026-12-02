from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import DateTime, Enum, String
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, JSONType, new_uuid
from app.models.enums import ProjectStatus


class Project(Base):
    """Table ``projects``."""

    __tablename__ = "projects"

    id: Mapped[str] = mapped_column(String(255), primary_key=True, default=new_uuid)
    name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    type: Mapped[str | None] = mapped_column(String(255), nullable=True)
    created_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=False), nullable=True)
    updated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=False), nullable=True)
    status: Mapped[ProjectStatus] = mapped_column(
        Enum(ProjectStatus, native_enum=False, length=255, values_callable=lambda e: [m.value for m in e]),
        nullable=False,
        default=ProjectStatus.IDLE,
    )
    user_id: Mapped[str] = mapped_column(String(255), nullable=False)
    # {"version", "elements", "settings", "libraries"} stored as jsonb
    design_json_data: Mapped[Any | None] = mapped_column(JSONType, nullable=True)
