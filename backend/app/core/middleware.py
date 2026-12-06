"""Pure ASGI request correlation and safe access-logging middleware."""

from __future__ import annotations

import logging
import re
import time
from uuid import uuid4

from starlette.datastructures import Headers, MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.core.logging import APP_LOGGER_NAME, request_id_var

_REQUEST_ID_HEADER = "x-request-id"
_SAFE_REQUEST_ID_PATTERN = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
_http_logger = logging.getLogger(f"{APP_LOGGER_NAME}.http")


def _extract_or_create_request_id(headers: Headers) -> str:
    candidate = headers.get(_REQUEST_ID_HEADER)
    if candidate and _SAFE_REQUEST_ID_PATTERN.fullmatch(candidate):
        return candidate
    return uuid4().hex


class RequestContextMiddleware:
    """Bind X-Request-ID correlation and baseline HTTP security headers."""

    def __init__(self, app: ASGIApp, *, hsts_enabled: bool = False) -> None:
        self.app = app
        self._hsts_enabled = hsts_enabled

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        headers = Headers(scope=scope)
        request_id = _extract_or_create_request_id(headers)
        state = scope.setdefault("state", {})
        if isinstance(state, dict):
            state["request_id"] = request_id

        path = str(scope.get("path", ""))
        is_sensitive_cache = any(
            seg in path
            for seg in (
                "/auth/",
                "/citizen/",
                "/staff/",
                "/ops/",
                "/notifications",
                "/complaints",
                "/historical",
                "/incidents",
                "/analytics",
                "/recommendations",
                "/master-data",
            )
        )
        token = request_id_var.set(request_id)
        start_time = time.perf_counter()
        status_code = 500

        async def send_with_request_id(message: Message) -> None:
            nonlocal status_code
            if message["type"] == "http.response.start":
                status_code = int(message["status"])
                mutable_headers = MutableHeaders(scope=message)
                mutable_headers[_REQUEST_ID_HEADER] = request_id
                mutable_headers.setdefault("x-content-type-options", "nosniff")
                mutable_headers.setdefault("x-frame-options", "DENY")
                mutable_headers.setdefault("referrer-policy", "no-referrer")
                mutable_headers.setdefault(
                    "permissions-policy",
                    "camera=(), microphone=(), geolocation=()",
                )
                mutable_headers.setdefault(
                    "content-security-policy",
                    "default-src 'none'; frame-ancestors 'none'",
                )
                if is_sensitive_cache:
                    mutable_headers.setdefault("cache-control", "no-store")
                if self._hsts_enabled:
                    mutable_headers.setdefault(
                        "strict-transport-security",
                        "max-age=31536000; includeSubDomains",
                    )
            await send(message)

        try:
            await self.app(scope, receive, send_with_request_id)
        finally:
            duration_ms = round((time.perf_counter() - start_time) * 1000.0, 2)
            _http_logger.info(
                "HTTP request completed",
                extra={
                    "context": {
                        "method": scope.get("method", "UNKNOWN"),
                        "path": scope.get("path", ""),
                        "status_code": status_code,
                        "duration_ms": duration_ms,
                    }
                },
            )
            request_id_var.reset(token)
