"""Helpers shared by the list endpoints (sorting, paging, LIKE escaping)."""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

from sqlalchemy import Select
from sqlalchemy.sql.elements import ColumnElement

from app.core.errors import BadRequestError
from app.models.enums import SortDirection

_SNAKE = re.compile(r"_([a-z])")


def _camel(name: str) -> str:
    return _SNAKE.sub(lambda m: m.group(1).upper(), name)


def blank_to_none(value: str | None) -> str | None:
    return None if value is None or not value.strip() else value


def apply_sort_and_page(
    stmt: Select[Any],
    *,
    sortable: Mapping[str, ColumnElement[Any]],
    id_column: ColumnElement[Any],
    sort_by: str | None,
    sort_direction: SortDirection | None,
    page: int,
    size: int,
) -> Select[Any]:
    """Apply ``ORDER BY`` and ``LIMIT/OFFSET``.

    ``sort_by`` takes the *entity property* names the Spring app exposed (``updatedAt``,
    ``excutedAt`` ...); snake_case spellings are accepted too. As in Spring, sorting is only
    applied when both ``sortBy`` and ``sortDirection`` are present. The primary key is always
    added as the last sort key so that pages are stable.
    """
    order: list[ColumnElement[Any]] = []
    if sort_by and sort_direction is not None:
        column = sortable.get(sort_by) or sortable.get(_camel(sort_by))
        if column is None:
            raise BadRequestError(f"Invalid sortBy: {sort_by}. Allowed: {', '.join(sorted(sortable))}")
        order.append(column.desc() if sort_direction is SortDirection.DESC else column.asc())
    order.append(id_column.asc())
    return stmt.order_by(*order).offset((page - 1) * size).limit(size)
