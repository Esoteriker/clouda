"""JSON helpers for talking to the external tools service (port of ``ToolsJsonUtil``)."""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any

from app.core.errors import AppError

_DESIGN_KEYS = ("version", "elements", "settings", "libraries")


def design_data_dict(raw: Mapping[str, Any] | None) -> dict[str, Any] | None:
    """Normalize stored design JSON to the four-key shape of ``DesignData`` (missing keys -> ``None``)."""
    if raw is None:
        return None
    return {key: raw.get(key) for key in _DESIGN_KEYS}


def wrap_onocs_json(design: Mapping[str, Any] | None) -> dict[str, Any]:
    """Build the request body of ``POST /<tool>/openJob``: ``{"input": {"onocsSchematic": <design>}}``."""
    return {"input": {"onocsSchematic": design_data_dict(design)}}


def _dig(node: Any, *path: str) -> Any:
    for key in path:
        if not isinstance(node, dict):
            return None
        node = node.get(key)
    return node


def extract_schematic(job_info_json: str) -> dict[str, Any]:
    """Pull ``finishedInfo.output.schematic`` out of a ``jobInfo`` response as a new design.

    The result carries ``version="v1"`` plus the schematic's ``elements`` and ``settings``;
    ``libraries`` is not part of tool output (same as the Spring implementation).
    """
    try:
        root = json.loads(job_info_json)
    except (TypeError, ValueError) as exc:
        raise AppError("Failed to extract schematic from jobInfo: response is not valid JSON", 502) from exc

    schematic = _dig(root, "finishedInfo", "output", "schematic")
    if schematic is None:
        raise AppError("Failed to extract schematic from jobInfo: schematic not found in jobInfo response", 502)

    elements = schematic.get("elements") if isinstance(schematic, dict) else None
    settings = schematic.get("settings") if isinstance(schematic, dict) else None
    for name, value in (("elements", elements), ("settings", settings)):
        if value is not None and not isinstance(value, dict):
            raise AppError(f"Failed to extract schematic from jobInfo: '{name}' must be an object", 502)

    return {"version": "v1", "elements": elements, "settings": settings, "libraries": None}
