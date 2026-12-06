"""Repository protocol for durable AI execution telemetry spans."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Protocol

from app.models.observability import TelemetryEventRecord


class TelemetryRepository(Protocol):
    """Port for persisting and querying correlated AI execution spans."""

    async def record_events(self, events: Sequence[TelemetryEventRecord]) -> None:
        """Persist one or more sanitized telemetry spans."""
        ...

    async def list_recent_events(
        self,
        *,
        limit: int = 500,
        complaint_id: str | None = None,
    ) -> tuple[TelemetryEventRecord, ...]:
        """Return recent telemetry spans ordered newest-first."""
        ...

    async def get_execution_events(
        self,
        execution_id: str,
    ) -> tuple[TelemetryEventRecord, ...]:
        """Return all spans belonging to a single execution ordered chronologically."""
        ...
