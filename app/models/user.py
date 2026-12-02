from __future__ import annotations

from typing import Any

from sqlalchemy import Enum, Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, JSONType, new_uuid
from app.models.enums import UserRole


class User(Base):
    """Table ``users`` - column names match what Hibernate generated for the Spring app."""

    __tablename__ = "users"

    id: Mapped[str] = mapped_column(String(255), primary_key=True, default=new_uuid)
    email: Mapped[str] = mapped_column(String(255), unique=True, nullable=False)
    username: Mapped[str] = mapped_column(String(255), nullable=False)
    password: Mapped[str] = mapped_column(String(255), nullable=False)
    role: Mapped[UserRole] = mapped_column(
        Enum(UserRole, native_enum=False, length=255, values_callable=lambda e: [m.value for m in e]),
        nullable=False,
    )
    cpu_credit: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    # JSON object stored as jsonb. The API exposes it as a JSON *string* (see UserInfo.profile).
    profile: Mapped[Any | None] = mapped_column(JSONType, nullable=True)
