"""Observability tracer protocol reserved for Langfuse integration."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Protocol


class ObservabilityTracer(Protocol):
    """Protocol for emitting structured telemetry events."""

    def is_enabled(self) -> bool:
        """Return True if an external observability sink is active."""
        ...

    def trace_event(
        self,
        name: str,
        *,
        attributes: Mapping[str, Any] | None = None,
    ) -> None:
        """Record an observability event with optional safe attributes."""
        ...
