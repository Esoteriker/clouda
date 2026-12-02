from __future__ import annotations

import uuid

from sqlalchemy import JSON
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase


class Base(DeclarativeBase):
    pass


# ``jsonb`` on PostgreSQL (same column type Hibernate created); plain JSON elsewhere (SQLite in tests).
# ``none_as_null`` stores Python ``None`` as SQL NULL instead of the JSON value ``null``.
JSONType = JSONB(none_as_null=True).with_variant(JSON(none_as_null=True), "sqlite")


def new_uuid() -> str:
    """String UUID primary key, the same format Hibernate's ``UUIDGenerator`` produced."""
    return str(uuid.uuid4())
