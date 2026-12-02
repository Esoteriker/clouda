"""Build the error bodies of the job endpoints (port of ``APIErrorResponse``).

Shape: ``{"message": <str>, "payload": {"type": ..., "details": ...}}``. When the tools service
already answered with such a body (anything containing ``payload``) it is passed through unchanged.
"""

from __future__ import annotations

import json
from typing import Any

import httpx


def _default_if_blank(value: str | None, default: str) -> str:
    return default if value is None or not value.strip() else value


def _safe_message(error: BaseException) -> str:
    return str(error) or error.__class__.__name__


def _try_parse_map(body: str | None) -> dict[str, Any] | None:
    if body is None or not body.strip():
        return None
    try:
        parsed = json.loads(body)
    except ValueError:
        return None
    return parsed if isinstance(parsed, dict) else None


def _from_downstream_body(message: str, body: str | None, error: BaseException) -> dict[str, Any]:
    parsed = _try_parse_map(body)
    if parsed is not None and "payload" in parsed:
        parsed.setdefault("message", _default_if_blank(message, "downstream error"))
        return parsed

    details = body if parsed is not None else _default_if_blank(body, _safe_message(error))
    return {
        "message": _default_if_blank(message, "downstream error"),
        "payload": {"type": "DownstreamError", "details": details},
    }


def generate_job_api_error_response(message: str, error: BaseException) -> dict[str, Any]:
    if isinstance(error, httpx.HTTPStatusError):
        return _from_downstream_body(message, error.response.text, error)

    return {
        "message": _default_if_blank(message, "internal error"),
        "payload": {"type": error.__class__.__name__, "details": _safe_message(error)},
    }
