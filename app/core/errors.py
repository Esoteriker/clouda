"""Application errors and the exception handlers that turn them into HTTP responses.

The JSON error envelope is the same one the Spring app produced (``GlobalExceptionHandler``):
``{"code": <int>, "message": <str>, "timestamp": <iso datetime>}``.
The frontend only reads ``response.data.message`` so keeping that shape keeps the UI working.
"""

from __future__ import annotations

import logging
from datetime import datetime
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from sqlalchemy.exc import SQLAlchemyError
from starlette.exceptions import HTTPException as StarletteHTTPException

logger = logging.getLogger(__name__)


class AppError(Exception):
    """Base class for errors that map to a specific HTTP status."""

    status_code = 500

    def __init__(self, message: str, status_code: int | None = None) -> None:
        super().__init__(message)
        self.message = message
        if status_code is not None:
            self.status_code = status_code


class BadRequestError(AppError):
    status_code = 400


class UnauthorizedError(AppError):
    status_code = 401


class ForbiddenError(AppError):
    status_code = 403


class NotFoundError(AppError):
    status_code = 404


class ConflictError(AppError):
    status_code = 409


class TokenExpiredError(UnauthorizedError):
    """JWT is well formed but expired (Spring: ``TokenExpiredException`` -> 401)."""


class InvalidTokenError(ForbiddenError):
    """JWT is malformed, tampered with or otherwise unusable (Spring: ``InvalidTokenException`` -> 403)."""


class JsonError(Exception):
    """Return an arbitrary JSON body with a status code (used by the job endpoints, whose
    error bodies are plain maps such as ``{"message": ...}`` rather than the standard envelope)."""

    def __init__(self, status_code: int, body: dict[str, Any]) -> None:
        super().__init__(str(body.get("message", "")))
        self.status_code = status_code
        self.body = body


def error_body(code: int, message: str) -> dict[str, Any]:
    return {"code": code, "message": message, "timestamp": datetime.now().isoformat()}


def _error_response(code: int, message: str) -> JSONResponse:
    return JSONResponse(status_code=code, content=error_body(code, message))


def _validation_message(exc: RequestValidationError) -> str:
    messages: list[str] = []
    for err in exc.errors():
        if err.get("type") == "value_error" and "ctx" in err and "error" in err["ctx"]:
            # custom validators raise ValueError with the user-facing text
            messages.append(str(err["ctx"]["error"]))
            continue
        loc = ".".join(str(p) for p in err.get("loc", ()) if p not in ("body", "query", "path"))
        messages.append(f"{loc}: {err.get('msg')}" if loc else str(err.get("msg")))
    return "; ".join(messages) or "Invalid request"


def register_exception_handlers(app: FastAPI) -> None:
    @app.exception_handler(AppError)
    async def _app_error(_: Request, exc: AppError) -> JSONResponse:
        return _error_response(exc.status_code, exc.message)

    @app.exception_handler(JsonError)
    async def _json_error(_: Request, exc: JsonError) -> JSONResponse:
        return JSONResponse(status_code=exc.status_code, content=exc.body)

    @app.exception_handler(RequestValidationError)
    async def _validation_error(_: Request, exc: RequestValidationError) -> JSONResponse:
        return _error_response(400, _validation_message(exc))

    @app.exception_handler(StarletteHTTPException)
    async def _http_error(_: Request, exc: StarletteHTTPException) -> JSONResponse:
        return _error_response(exc.status_code, str(exc.detail))

    @app.exception_handler(Exception)
    async def _unexpected(_: Request, exc: Exception) -> JSONResponse:
        logger.exception("Unhandled error while processing request")
        if isinstance(exc, SQLAlchemyError):
            # Driver messages embed the SQL text (and could embed values such as password hashes):
            # that belongs in the log, not in a response body.
            return _error_response(500, "Server error: database operation failed")
        return _error_response(500, f"Server error: {exc}")
