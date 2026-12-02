from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, field_validator
from pydantic.alias_generators import to_camel

from app.models.enums import SortDirection


class CamelModel(BaseModel):
    """JSON uses camelCase (``projectId``), Python uses snake_case; both are accepted on input."""

    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True, from_attributes=True)


class PageParams(CamelModel):
    """Paging/sorting query parameters shared by every list endpoint.

    Mirrors the Spring DTOs: out-of-range values are *coerced* (``page<=0 -> 1``, ``size<=0 -> 10``)
    rather than rejected, and ``page`` is 1-based.
    """

    page: int = 1
    size: int = 10
    sort_by: str | None = None
    sort_direction: SortDirection | None = None

    @field_validator("page", mode="before")
    @classmethod
    def _normalize_page(cls, value: Any) -> Any:
        try:
            number = int(value)
        except (TypeError, ValueError):
            return value  # let pydantic report the type error
        return number if number > 0 else 1

    @field_validator("size", mode="before")
    @classmethod
    def _normalize_size(cls, value: Any) -> Any:
        try:
            number = int(value)
        except (TypeError, ValueError):
            return value
        return number if number > 0 else 10

    @field_validator("sort_direction", mode="before")
    @classmethod
    def _blank_direction(cls, value: Any) -> Any:
        return None if isinstance(value, str) and not value.strip() else value


class MessageOut(BaseModel):
    message: str
