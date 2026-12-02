"""The authenticated caller of a request, and the single ownership rule of the application."""

from __future__ import annotations

from dataclasses import dataclass

from app.models.enums import UserRole


@dataclass(frozen=True)
class CurrentUser:
    id: str
    email: str
    username: str
    role: UserRole

    @property
    def is_admin(self) -> bool:
        return self.role == UserRole.ADMIN

    def can_access(self, owner_id: str) -> bool:
        """Every project, job and profile belongs to one user: its owner and administrators may use it.

        The role comes from the database on every request, so promoting/demoting someone applies immediately.
        """
        return self.is_admin or self.id == owner_id
