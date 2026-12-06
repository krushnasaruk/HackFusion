"""Typed application and domain exceptions with HTTP status mappings."""

from __future__ import annotations

from typing import Any


class AppError(Exception):
    """Base exception for expected, structured application errors."""

    def __init__(
        self,
        message: str,
        *,
        code: str = "application_error",
        status_code: int = 400,
        details: dict[str, Any] | list[Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.code = code
        self.status_code = status_code
        self.details = details


class ValidationAppError(AppError):
    """Raised when domain or input validation fails."""

    def __init__(
        self,
        message: str,
        *,
        code: str = "validation_error",
        details: dict[str, Any] | list[Any] | None = None,
    ) -> None:
        super().__init__(message, code=code, status_code=422, details=details)


class AuthenticationError(AppError):
    """Raised when an actor lacks valid authentication credentials."""

    def __init__(
        self,
        message: str = "Authentication is required to access this resource.",
        *,
        code: str = "authentication_required",
    ) -> None:
        super().__init__(message, code=code, status_code=401)


class AuthorizationError(AppError):
    """Raised when an authenticated actor lacks required permissions."""

    def __init__(
        self,
        message: str = "You do not have permission to perform this action.",
        *,
        code: str = "forbidden",
    ) -> None:
        super().__init__(message, code=code, status_code=403)


class NotFoundError(AppError):
    """Raised when a requested resource does not exist."""

    def __init__(
        self,
        message: str = "The requested resource was not found.",
        *,
        code: str = "not_found",
    ) -> None:
        super().__init__(message, code=code, status_code=404)


class ConflictError(AppError):
    """Raised when an operation conflicts with existing state."""

    def __init__(
        self,
        message: str = "The request conflicts with current resource state.",
        *,
        code: str = "conflict",
    ) -> None:
        super().__init__(message, code=code, status_code=409)


class ServiceUnavailableError(AppError):
    """Raised when a required backing dependency is unavailable."""

    def __init__(
        self,
        message: str = "Service is temporarily unavailable.",
        *,
        code: str = "service_unavailable",
        details: dict[str, Any] | list[Any] | None = None,
    ) -> None:
        super().__init__(message, code=code, status_code=503, details=details)


class RateLimitError(AppError):
    """Raised when caller request quota exceeds configured rate limits."""

    def __init__(
        self,
        message: str = "Too many requests. Please try again later.",
        *,
        code: str = "rate_limit_exceeded",
        details: dict[str, Any] | list[Any] | None = None,
    ) -> None:
        super().__init__(message, code=code, status_code=429, details=details)
