from __future__ import annotations

from typing import Any

from pydantic import Field, field_validator

from app.models.enums import UserRole
from app.schemas.common import CamelModel, PageParams


class RegisterRequest(CamelModel):
    username: str
    email: str
    password: str


class LoginRequest(CamelModel):
    email: str
    password: str


class UserInfo(CamelModel):
    """Body of the login/register responses.

    ``name`` (not ``username``) and ``profile`` as a JSON *string* are what the frontend expects.
    """

    id: str
    email: str
    name: str
    role: UserRole
    cpu_credit: int | None = None
    profile: str | None = None


class UpdateRequest(CamelModel):
    email: str | None = None
    password: str | None = None
    username: str | None = None


class ChangePasswordRequest(CamelModel):
    email: str
    old_password: str
    new_password: str


class ForgotPasswordRequest(CamelModel):
    email: str


class VerifyResetCodeRequest(CamelModel):
    identifier: str
    code: str


class InviteRequest(CamelModel):
    email: str
    host_mail: str


class CpuCreditChangeRequest(CamelModel):
    cpu_credit: int | None = Field(default=None, validate_default=True)

    @field_validator("cpu_credit")
    @classmethod
    def _check(cls, value: int | None) -> int:
        if value is None:
            raise ValueError("cpu credit can't be null")
        if value < 0:
            raise ValueError("cpu credit must be at least 0")
        return value


class RoleChangeRequest(CamelModel):
    role: UserRole | None = Field(default=None, validate_default=True)

    @field_validator("role", mode="before")
    @classmethod
    def _check(cls, value: Any) -> Any:
        if value is None:
            raise ValueError("role can't be null")
        return value.upper() if isinstance(value, str) else value


class UserListItem(CamelModel):
    id: str
    email: str
    username: str
    role: str
    cpu_credit: int | None = None


class UserFilter(PageParams):
    role: UserRole | None = None
    search: str | None = None
    min_cpu_credit: int | None = None
    max_cpu_credit: int | None = None

    @field_validator("role", mode="before")
    @classmethod
    def _role(cls, value: Any) -> Any:
        if isinstance(value, str):
            return value.strip().upper() or None
        return value
