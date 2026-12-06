"""Shared API response envelopes."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel


class ErrorResponse(BaseModel):
    """Consistent error envelope returned across all API error conditions."""

    code: str
    message: str
    request_id: str | None = None
    details: dict[str, Any] | list[Any] | None = None
