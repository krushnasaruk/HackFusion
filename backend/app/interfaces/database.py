"""Database readiness interface decoupled from concrete persistence drivers."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

from app.models.enums import HealthStatus


@dataclass(frozen=True, slots=True)
class DatabaseHealthResult:
    """Result returned by a database readiness probe."""

    status: HealthStatus
    backend: str
    detail: str


class DatabaseProbe(Protocol):
    """Protocol for checking backing database readiness."""

    async def check_health(self) -> DatabaseHealthResult:
        """Inspect backing database availability and return a health summary."""
        ...
