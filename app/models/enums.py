from __future__ import annotations

import enum


class UserRole(str, enum.Enum):
    ADMIN = "ADMIN"
    GUEST = "GUEST"


class ProjectStatus(str, enum.Enum):
    IDLE = "IDLE"
    BUSY = "BUSY"


class JobStatus(str, enum.Enum):
    RUNNING = "RUNNING"
    TERMINATED = "TERMINATED"
    FAILED = "FAILED"


class SortDirection(str, enum.Enum):
    ASC = "ASC"
    DESC = "DESC"

    @classmethod
    def _missing_(cls, value: object) -> SortDirection | None:
        # The frontend sends ASC/DESC; be lenient about case.
        if isinstance(value, str):
            return cls.__members__.get(value.strip().upper())
        return None
