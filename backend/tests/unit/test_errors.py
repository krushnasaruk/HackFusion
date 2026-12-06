"""Unit tests for typed domain and application error classes."""

from __future__ import annotations

import pytest

from app.core.errors import (
    AppError,
    AuthenticationError,
    AuthorizationError,
    ConflictError,
    NotFoundError,
    ServiceUnavailableError,
    ValidationAppError,
)

pytestmark = pytest.mark.unit


@pytest.mark.parametrize(
    ("exc", "expected_status", "expected_code"),
    [
        (AppError("generic"), 400, "application_error"),
        (ValidationAppError("bad field"), 422, "validation_error"),
        (AuthenticationError(), 401, "authentication_required"),
        (AuthorizationError(), 403, "forbidden"),
        (NotFoundError(), 404, "not_found"),
        (ConflictError(), 409, "conflict"),
        (ServiceUnavailableError(), 503, "service_unavailable"),
    ],
)
def test_error_hierarchy_status_and_codes(
    exc: AppError,
    expected_status: int,
    expected_code: str,
) -> None:
    assert exc.status_code == expected_status
    assert exc.code == expected_code
