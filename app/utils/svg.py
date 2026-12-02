"""Extract the SVG document from a tool's ``jobInfo`` response (port of ``SvgExtractor``)."""

from __future__ import annotations

import json
from typing import Any

from app.core.errors import AppError

_MISSING = object()


def find_value(node: Any, key: str) -> Any:
    """Depth-first search for the first field called ``key`` (Jackson ``JsonNode.findValue``).

    Fields are visited in document order; an object's own field is checked before descending into it.
    """
    if isinstance(node, dict):
        for name, value in node.items():
            if name == key:
                return value
            found = find_value(value, key)
            if found is not _MISSING:
                return found
    elif isinstance(node, list):
        for item in node:
            found = find_value(item, key)
            if found is not _MISSING:
                return found
    return _MISSING


def _as_text(value: Any) -> str:
    """Jackson ``JsonNode.asText()``: scalars as text, containers as an empty string."""
    if isinstance(value, str):
        return value
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return str(value)
    return ""


def extract_svg(job_info_json: str) -> str:
    try:
        root = json.loads(job_info_json)
    except (TypeError, ValueError) as exc:
        raise AppError("Failed to parse jobInfo JSON", 502) from exc
    found = find_value(root, "svg")
    if found is _MISSING or found is None:
        raise AppError("svg field not found in jobInfo response", 502)
    return _as_text(found)
