"""Audit sink interface for recording immutable system and AI_SYSTEM actions."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Protocol

from app.models.audit import AuditEntry


class AuditSink(Protocol):
    """Protocol for persisting and querying audit trail entries."""

    async def record(self, entry: AuditEntry) -> None:
        """Persist a validated audit entry."""
        ...

    async def list_entries(self, *, complaint_id: str | None = None) -> Sequence[AuditEntry]:
        """Retrieve recorded audit entries, optionally filtered by complaint_id."""
        ...
