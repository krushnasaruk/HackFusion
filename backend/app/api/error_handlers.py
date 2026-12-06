"""Centralized FastAPI exception handlers returning uniform JSON error envelopes."""

from __future__ import annotations

import logging
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.core.errors import AppError, AuthenticationError
from app.core.logging import APP_LOGGER_NAME, request_id_var
from app.schemas.common import ErrorResponse

_error_logger = logging.getLogger(f"{APP_LOGGER_NAME}.errors")


def _resolve_request_id(request: Request) -> str | None:
    state_request_id = getattr(request.state, "request_id", None)
    if isinstance(state_request_id, str) and state_request_id:
        return state_request_id
    return request_id_var.get()


def _error_json_response(
    *,
    status_code: int,
    code: str,
    message: str,
    request_id: str | None,
    details: dict[str, Any] | list[Any] | None = None,
    extra_headers: dict[str, str] | None = None,
) -> JSONResponse:
    payload = ErrorResponse(
        code=code,
        message=message,
        request_id=request_id,
        details=details,
    )
    headers: dict[str, str] = {}
    if request_id:
        headers["X-Request-ID"] = request_id
    if extra_headers:
        headers.update(extra_headers)
    return JSONResponse(
        status_code=status_code,
        content=payload.model_dump(exclude_none=True),
        headers=headers or None,
    )


async def _handle_app_error(request: Request, exc: Exception) -> JSONResponse:
    if not isinstance(exc, AppError):
        return await _handle_unexpected_error(request, exc)
    request_id = _resolve_request_id(request)
    extra = {"WWW-Authenticate": "Bearer"} if isinstance(exc, AuthenticationError) else None
    return _error_json_response(
        status_code=exc.status_code,
        code=exc.code,
        message=exc.message,
        request_id=request_id,
        details=exc.details,
        extra_headers=extra,
    )


async def _handle_validation_error(request: Request, exc: Exception) -> JSONResponse:
    if not isinstance(exc, RequestValidationError):
        return await _handle_unexpected_error(request, exc)
    request_id = _resolve_request_id(request)
    sanitized_errors = [
        {
            "loc": list(err.get("loc", ())),
            "msg": str(err.get("msg", "Invalid input.")),
            "type": str(err.get("type", "value_error")),
        }
        for err in exc.errors()
    ]
    return _error_json_response(
        status_code=422,
        code="validation_error",
        message="Request validation failed.",
        request_id=request_id,
        details=sanitized_errors,
    )


async def _handle_http_exception(request: Request, exc: Exception) -> JSONResponse:
    if not isinstance(exc, StarletteHTTPException):
        return await _handle_unexpected_error(request, exc)
    request_id = _resolve_request_id(request)
    response = _error_json_response(
        status_code=exc.status_code,
        code=f"http_{exc.status_code}",
        message=str(exc.detail),
        request_id=request_id,
    )
    if exc.headers:
        for header_name, header_value in exc.headers.items():
            response.headers.setdefault(header_name, header_value)
    if exc.status_code == 401:
        response.headers.setdefault("WWW-Authenticate", "Bearer")
    return response


async def _handle_unexpected_error(request: Request, exc: Exception) -> JSONResponse:
    request_id = _resolve_request_id(request)
    token = request_id_var.set(request_id)
    try:
        _error_logger.error(
            "Unhandled exception during request processing",
            exc_info=(type(exc), exc, exc.__traceback__),
            extra={"context": {"path": request.url.path, "method": request.method}},
        )
    finally:
        request_id_var.reset(token)
    return _error_json_response(
        status_code=500,
        code="internal_server_error",
        message="An unexpected internal error occurred.",
        request_id=request_id,
    )


def register_exception_handlers(app: FastAPI) -> None:
    """Attach standardized error handlers to a FastAPI application instance."""
    app.add_exception_handler(AppError, _handle_app_error)
    app.add_exception_handler(RequestValidationError, _handle_validation_error)
    app.add_exception_handler(StarletteHTTPException, _handle_http_exception)
    app.add_exception_handler(Exception, _handle_unexpected_error)
